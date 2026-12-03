package net.vpngate.tv.engine

/**
 * Turns a feed row into the OpenVPN profile we hand to the tunnel backend.
 *
 * VPNGate publishes each relay's own profile base64-encoded in the CSV, with
 * the CA, certificate, key and `vpn`/`vpn` credentials already inlined, so no
 * files are written and nothing has to be fetched a second time.
 */
object Ovpn {

    private val REMOTE = Regex("(?im)^\\s*remote\\s+\\S+(?:\\s+\\d+)?\\s*$")
    private val LINE_SPLIT = Regex("\\r\\n|\\n|\\r")

    /** Decode a base64 profile, or null when the row carries nothing usable. */
    fun decode(base64: String): String? {
        val text = Base64.decode(base64) ?: return null
        val cleaned = text.replace("\u0000", "").trim()
        if (cleaned.isEmpty()) return null
        if (!cleaned.contains("client", ignoreCase = true)) return null
        return cleaned
    }

    /**
     * The profile for one relay: decoded, newline-normalised, and with the
     * `remote` line pinned to the endpoint we actually probed. A feed that
     * lists a different IP in the profile than in its IP column would
     * otherwise silently tunnel to somewhere we never measured.
     */
    fun prepare(server: Server, base64: String = server.ovpnBase64): String? {
        val decoded = decode(base64) ?: return null
        val lines = decoded.split(LINE_SPLIT).filter { it.isNotBlank() }
        val remote = "remote ${server.ip} ${server.port}"
        val rewritten = ArrayList<String>(lines.size + 1)
        var replaced = false
        for (line in lines) {
            if (REMOTE.matches(line)) {
                if (!replaced) {
                    rewritten += remote
                    replaced = true
                }
                continue
            }
            rewritten += line
        }
        if (!replaced) rewritten.add(1.coerceAtMost(rewritten.size), remote)
        return rewritten.joinToString("\n") + "\n"
    }

    /** Does this profile already carry inline credentials? */
    fun hasInlineAuth(profile: String): Boolean =
        profile.contains("<auth-user-pass>", ignoreCase = true) ||
            Regex("(?im)^\\s*auth-user-pass\\s*$").containsMatchIn(profile)
}

/**
 * Small base64 decoder: `java.util.Base64` is API 26 and `android.util.Base64`
 * is not available to the JVM unit tests, so the engine carries its own.
 */
internal object Base64 {
    private const val ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

    fun decode(input: String): String? {
        val trimmed = input.trim()
        if (trimmed.isEmpty()) return null
        val out = ByteArray(trimmed.length / 4 * 3 + 3)
        var outIndex = 0
        var buffer = 0
        var bits = 0
        var padding = 0
        for (ch in trimmed) {
            if (ch == '=' ) {
                padding++
                continue
            }
            if (padding > 0) return null
            val value = ALPHABET.indexOf(ch)
            if (value < 0) {
                if (ch.isWhitespace()) continue
                // URL-safe variants appear in the wild; accept them.
                val alt = when (ch) {
                    '-' -> 62
                    '_' -> 63
                    else -> return null
                }
                buffer = (buffer shl 6) or alt
                bits += 6
            } else {
                buffer = (buffer shl 6) or value
                bits += 6
            }
            if (bits >= 8) {
                bits -= 8
                out[outIndex++] = ((buffer shr bits) and 0xFF).toByte()
            }
        }
        if (outIndex == 0) return null
        return String(out, 0, outIndex, Charsets.UTF_8)
    }
}
