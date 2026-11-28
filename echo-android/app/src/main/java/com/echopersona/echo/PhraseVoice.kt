package com.echopersona.echo

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** Echo's voice for the lines he says again and again, kept on the tablet so they play at once (no wait for the Mac's voice).
 *  ONLY two kinds of line are stored: the app's own fixed lines, and lines the Mac's survey of Echo's past replies found said 3+ times
 *  (echolink/voicestats.py). Anything else, a new or rarely spoken line, is never stored: it's spoken from the Mac as before.
 *  Once a day the list is re-checked: lines no longer on it are deleted, and if Echo's voice was changed every clip is thrown away. */
object PhraseVoice {
    const val RATE = 24000
    const val MAX_CHARS = 90                     // the voice speaks one piece at a time, longer lines are split before they get here
    private val mem = java.util.concurrent.ConcurrentHashMap<String, ByteArray>()
    private var dir: java.io.File? = null
    private var prefs: android.content.SharedPreferences? = null

    val FIXED = listOf("Which one do you mean?", "Which one should I call?", "Okay, your notifications are cleared.",
        "I couldn't clear them just now. Try again in a moment.", "Okay, game cleared.")

    fun init(ctx: Context) {
        dir = java.io.File(ctx.filesDir, "phrases").apply { mkdirs() }
        prefs = ctx.getSharedPreferences("phrasevoice", Context.MODE_PRIVATE)
    }

    private fun key(t: String) = java.security.MessageDigest.getInstance("SHA-1").digest(t.trim().toByteArray()).joinToString("") { "%02x".format(it) }.take(16)
    private fun file(t: String) = dir?.let { java.io.File(it, key(t) + ".pcm") }

    /** The stored audio for this exact line, or null (then the Mac speaks it). */
    fun get(text: String): ByteArray? {
        val t = text.trim()
        if (t.isEmpty() || t.length > MAX_CHARS) return null
        mem[key(t)]?.let { return it }
        return file(t)?.takeIf { it.exists() && it.length() > 400 }?.let { f -> try { f.readBytes().also { mem[key(t)] = it } } catch (_: Exception) { null } }
    }

    private fun trimEnds(pcm: ByteArray): ByteArray {      // cut leading/trailing silence so the line starts and ends at once
        val n = pcm.size / 2
        fun amp(i: Int) = kotlin.math.abs(((pcm[2 * i + 1].toInt() shl 8) or (pcm[2 * i].toInt() and 0xff)).toShort().toInt())
        var a = 0; while (a < n && amp(a) < 450) a++
        var b = n - 1; while (b > a && amp(b) < 450) b--
        if (a >= b) return pcm
        a = maxOf(0, a - RATE / 40); b = minOf(n - 1, b + RATE / 8)
        return pcm.copyOfRange(a * 2, (b + 1) * 2)
    }

    /** Three takes of the whole line; keep the middle one by length (the voice sometimes rushes or drops words, and a stored take is reused). */
    private fun fetch(link: EchoLink, text: String): ByteArray? {
        val takes = ArrayList<ByteArray>()
        repeat(3) {
            try {
                link.ttsCall(text).execute().use { r ->
                    if (r.isSuccessful && (r.header("X-Sample-Rate")?.toIntOrNull() ?: RATE) == RATE) {
                        val b = trimEnds(r.body!!.bytes())
                        val secs = b.size / 2.0 / RATE
                        if (secs >= text.length / 22.0) takes += b            // shorter than ~22 characters a second means words were dropped
                    }
                }
            } catch (_: Exception) { }
        }
        return takes.sortedBy { it.size }.let { if (it.isEmpty()) null else it[it.size / 2] }
    }

    /** Bring the stored lines in line with [wanted]. Runs only while [idle] (never competes with Echo talking). Returns how many were added. */
    suspend fun sync(link: EchoLink?, voice: String, wanted: List<String>, idle: () -> Boolean): Int = withContext(Dispatchers.IO) {
        val d = dir ?: return@withContext 0
        if (link == null) return@withContext 0
        if (prefs?.getString("voice", null) != voice) {            // Echo's voice changed (or first run): start clean
            d.listFiles()?.forEach { it.delete() }; mem.clear()
            prefs?.edit()?.putString("voice", voice)?.apply()
        }
        val lines = wanted.map { it.trim() }.filter { it.isNotEmpty() && it.length <= MAX_CHARS }.distinct()
        val keep = lines.map { key(it) }.toSet()
        d.listFiles()?.forEach { f -> if (f.name.removeSuffix(".pcm") !in keep) { f.delete(); mem.remove(f.name.removeSuffix(".pcm")) } }   // no longer common: delete
        var added = 0
        for (t in lines) {
            if (file(t)?.exists() == true) continue
            while (!idle()) delay(2000)
            val b = fetch(link, t) ?: continue
            try { file(t)?.writeBytes(b); mem[key(t)] = b; added++ } catch (_: Exception) { }
        }
        added
    }

    suspend fun survey(link: EchoLink?): Pair<String, List<String>>? = withContext(Dispatchers.IO) {
        try {
            link?.let { val j: JSONObject = it.http.getJson("${it.base}/v1/voice/frequent", it.session)
                val a = j.optJSONArray("phrases"); j.optString("voice") to (0 until (a?.length() ?: 0)).map { i -> a!!.getString(i) } }
        } catch (_: Exception) { null }
    }

    fun dueToday(): Boolean = System.currentTimeMillis() - (prefs?.getLong("last", 0L) ?: 0L) > 20 * 3600_000L
    fun markDone() { prefs?.edit()?.putLong("last", System.currentTimeMillis())?.apply() }
}
