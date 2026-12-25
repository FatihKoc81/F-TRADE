package com.ftrade.app

import org.junit.Assert.*
import org.junit.Test
import java.net.URL

class UpdatePolicyTest {
    @Test fun onlyExpectedReleaseAsset() {
        val tag = "ftrade-test-v1.16.2"
        val asset = "F-TRADE-1.16.2-Test.apk"
        val expected = "https://github.com/FatihKoc81/F-TRADE/releases/download/$tag/$asset"
        assertTrue(UpdatePolicy.assetUrl(tag, asset, expected))
        assertFalse(UpdatePolicy.assetUrl(tag, asset, expected.replace("github.com", "evil.example")))
        assertFalse(UpdatePolicy.assetUrl(tag, asset, expected + "?redirect=true"))
        assertFalse(UpdatePolicy.assetUrl(tag, asset, expected.replace(asset, "wrong.apk")))
    }
    @Test fun redirectsAreHttpsAndGitHubOnly() {
        assertTrue(UpdatePolicy.trustedDownload(URL("https://github.com/example")))
        assertTrue(UpdatePolicy.trustedDownload(URL("https://release-assets.githubusercontent.com/example")))
        assertFalse(UpdatePolicy.trustedDownload(URL("http://github.com/example")))
        assertFalse(UpdatePolicy.trustedDownload(URL("https://github.com.attacker.example/example")))
        assertFalse(UpdatePolicy.trustedDownload(URL("https://user@github.com/example")))
        assertFalse(UpdatePolicy.trustedDownload(URL("https://github.com:8443/example")))
    }
    @Test fun preventsStaleOrUnexpectedVersionAndOversizedDownload() {
        assertTrue(UpdatePolicy.acceptsVersion(10,11))
        assertFalse(UpdatePolicy.acceptsVersion(10,10))
        assertFalse(UpdatePolicy.acceptsVersion(10,9))
        assertFalse(UpdatePolicy.acceptsVersion(10,12,11))
        assertTrue(UpdatePolicy.acceptsVersion(10,11,11))
        assertFalse(UpdatePolicy.safeSize(0))
        assertFalse(UpdatePolicy.safeSize(Long.MAX_VALUE))
        assertTrue(UpdatePolicy.safeSize(1024*1024))
    }
    @Test fun checksDigestWhenPublished() {
        val hex = "a".repeat(64)
        assertTrue(UpdatePolicy.validDigest(null,hex))
        assertTrue(UpdatePolicy.validDigest("sha256:$hex",hex))
        assertFalse(UpdatePolicy.validDigest("sha256:$hex","b".repeat(64)))
        assertFalse(UpdatePolicy.validDigest("untrusted",hex))
    }
}
