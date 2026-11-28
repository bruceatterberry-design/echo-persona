package com.echopersona.echo

import android.content.Context
import android.content.SharedPreferences
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import org.json.JSONArray
import org.json.JSONObject

/** NewTricks plugins the Mac says are running. Kept in memory (and on the device) so a plugin with a `local` section works at once,
 *  with no trip to the Mac. Loading/offloading is done on the NewTricks screen or the Mac; the app picks the change up within 30 s. */
object Plugins {
    @Volatile var running: List<JSONObject> = emptyList()
    /** Counts changes to the running list, so the screen can react (a plugin loaded or offloaded). */
    val rev = mutableStateOf(0)
    /** The one active plugin that has a card to show beside Echo (several may be active: the pane then shows a swipe carousel, PluginCarousel.kt). */
    /** The plugin whose card shows beside Echo. A background plugin (Communications) is only the active card when nothing else is loaded: otherwise its pane stays closed. */
    fun activeCard(): JSONObject? {
        val ok = { it: JSONObject -> it.optBoolean("enabled", true) && (it.optJSONObject("card")?.let { c -> (c.optJSONArray("menu")?.length() ?: 0) > 0 || (c.optJSONArray("lines")?.length() ?: 0) > 0 } ?: false) }
        // a plugin Echo loaded on demand does not pop its pane open by itself (the owner, 2026-11-13); it still shows in the swipe carousel
        return running.firstOrNull { ok(it) && !it.optBoolean("background") && !it.optBoolean("ondemand") } ?: running.firstOrNull { ok(it) && it.optBoolean("background") && !it.optBoolean("pane_blocked") }
    }
    private var prefs: SharedPreferences? = null

    fun init(ctx: Context) {
        prefs = ctx.getSharedPreferences("newtricks", Context.MODE_PRIVATE)
        prefs?.getString("running", null)?.let { s -> runCatching { set(JSONArray(s)) } }
    }

    fun update(j: JSONObject) {
        val arr = j.optJSONArray("running") ?: return
        set(arr)
        prefs?.edit()?.putString("running", arr.toString())?.apply()
    }

    private fun set(arr: JSONArray) {
        running = (0 until arr.length()).map { arr.getJSONObject(it) }
        rev.value = rev.value + 1
        Dice.use(running.firstNotNullOfOrNull { p -> p.optJSONObject("local")?.takeIf { it.optString("engine") == "dice" } })
    }

    suspend fun refresh(link: EchoLink?) = withContext(Dispatchers.IO) {
        try { link?.let { update(it.http.getJson("${it.base}/v1/plugins", it.session)) } } catch (_: Exception) { }
    }
}

/** The dice plugin's engine. Rolls here on the tablet from the plugin's own `local` data (games, dice), announces only the numbers. */
object Dice {
    class Shown(val id: Long, val dice: List<Int>, val sides: Int, val label: String)

    @Volatile private var spec: JSONObject? = null
    @Volatile var game: String? = null
    val inGame: Boolean get() = game != null && spec != null
    val active: Boolean get() = spec != null
    var shown by mutableStateOf<Shown?>(null)
    private val rnd = java.security.SecureRandom()
    private var seq = 0L

    fun use(local: JSONObject?) {
        spec = local
        if (local == null) { game = null; shown = null }
        else if (game != null && local.optJSONObject("games")?.has(game!!) != true) game = null
    }

    private val words = mapOf("a" to 1, "an" to 1, "one" to 1, "two" to 2, "three" to 3, "four" to 4, "five" to 5, "six" to 6, "seven" to 7, "eight" to 8,
        "nine" to 9, "ten" to 10, "eleven" to 11, "twelve" to 12, "twenty" to 20)
    private val rollWord = Regex("""\b(roll|rolls|throw|toss|shake|reroll|re-roll)\b""")
    private val diceTerm = Regex("""\bdie\b|\bdice\b|\bd\s?\d{1,4}\b|\b\d{1,2}\s?d\s?\d{1,4}\b|\bsided\b|\bpercentile\b""")
    private val setWord = Regex("""\b(play|playing|plays|start|starting|begin|switch(?:ing)? to|game of|game is|game:)\b""")
    private val endGame = Regex("""(done|finished|through) (playing|with)|stop (playing|the game)|end (the |this )?game|no more (game|dice)|clear (the )?game""")
    private val ndm = Regex("""\b(\d{1,2})\s?d\s?(\d{1,4})\b""")
    private val dm = Regex("""\bd\s?(\d{1,4})\b""")
    private val sided = Regex("""\b(\d{1,4}|four|six|eight|ten|twelve|twenty)[\s-]sided\b""")
    private val countDice = Regex("""\b(\d{1,2}|an?|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:\w+\s+)?(?:dice|die)\b""")
    private val modifier = Regex("""(plus|\+|add|minus|-|subtract|take away)\s*(\d{1,3})\b""")

    private fun norm(s: String) = s.lowercase().replace("’", "'").replace("&", " and ").replace("'", "").replace(Regex("""\s+"""), " ").trim()
    private fun has(text: String, n: String) = Regex("(?<![a-z0-9])" + Regex.escape(n) + "(?![a-z0-9])").containsMatchIn(text)

    private fun findGame(t: String, games: JSONObject): String? {
        var best: String? = null; var len = 0
        for (k in games.keys()) {
            val g = games.getJSONObject(k)
            val names = mutableListOf(k, norm(g.optString("name")))
            g.optJSONArray("aliases")?.let { a -> for (i in 0 until a.length()) names += norm(a.getString(i)) }
            for (n in names) if (n.length > len && has(t, n)) { best = k; len = n.length }
        }
        return best
    }

    private fun num(s: String) = s.toIntOrNull() ?: words[s]

    /** The line to announce for what was said, or null if this isn't for the dice. */
    fun handle(said: String): String? {
        val sp = spec ?: return null
        val games = sp.optJSONObject("games") ?: return null
        val t = norm(said)
        if (endGame.containsMatchIn(t) && game != null) { game = null; return "Okay, game cleared." }
        val named = findGame(t, games)
        var setNow = false
        if (named != null && (setWord.containsMatchIn(t) || (game == null && (rollWord.containsMatchIn(t) || diceTerm.containsMatchIn(t))))) { game = named; setNow = true }
        val g = game?.let { games.optJSONObject(it) }
        val wantsRoll = rollWord.containsMatchIn(t) && (diceTerm.containsMatchIn(t) || g != null)
        if (!wantsRoll) {
            if (!setNow || g == null) return null
            shown = null
            return "${g.optString("name").replace("&", "and")}. ${g.optInt("count")} ${if (g.optInt("count") == 1) "die" else "dice"}."
        }
        // which dice
        val none = sp.optJSONObject("no_game")
        var count: Int? = null; var sides: Int? = null
        ndm.find(t)?.let { count = it.groupValues[1].toInt(); sides = it.groupValues[2].toInt() }
        if (sides == null) dm.find(t)?.let { sides = it.groupValues[1].toInt(); count = 1 }
        if (sides == null) sided.find(t)?.let { sides = num(it.groupValues[1]); count = 1 }
        if (sides == null && Regex("""\bpercentile\b""").containsMatchIn(t)) { sides = 100; count = 1 }
        val explicitCount = countDice.find(t)?.let { num(it.groupValues[1]) }
        if (explicitCount != null) count = explicitCount
        val dieSpecGiven = sides != null
        val c = (count ?: g?.optInt("count") ?: none?.optInt("count") ?: 2).coerceIn(1, 20)
        val s = (sides ?: g?.optInt("sides") ?: none?.optInt("sides") ?: 6).coerceIn(2, 1000)
        val mod = modifier.find(t)?.let { m -> val n = m.groupValues[2].toInt(); if (m.groupValues[1] in listOf("minus", "-", "subtract", "take away")) -n else n } ?: 0
        val adv = Regex("""\badvantage\b""").containsMatchIn(t) && !Regex("""\bdisadvantage\b""").containsMatchIn(t)
        val dis = Regex("""\bdisadvantage\b""").containsMatchIn(t)
        val faces = ArrayList<Int>()
        val line: String
        if ((adv || dis) && s == 20 && c <= 2) {
            val a = rnd.nextInt(20) + 1; val b = rnd.nextInt(20) + 1
            faces += a; faces += b
            line = ((if (adv) maxOf(a, b) else minOf(a, b)) + mod).toString()
        } else {
            repeat(c) { faces += rnd.nextInt(s) + 1 }
            if (g?.optString("sort") == "desc") faces.sortDescending()
            val total = faces.sum() + mod
            val say = if (g != null && !(dieSpecGiven && g.optString("say") == "list")) g.optString("say", "both") else if (c == 1) "total" else "both"
            val list = faces.joinToString(", ")
            var l = when (say) { "list" -> list; "total" -> total.toString(); else -> "$list. Total $total" }
            if (mod != 0 && say == "list") l += if (mod > 0) " plus $mod" else " minus ${-mod}"
            if (g?.optBoolean("doubles") == true && c == 2 && faces[0] == faces[1]) l += ". Doubles"
            line = "$l."
        }
        shown = Shown(++seq, faces, s, if (mod != 0) (if (mod > 0) "+$mod" else "$mod") else "")
        return line
    }
}

/** The dice, rolling, with each number beside it. Timed steps (not Compose animations) so it also moves with "Remove animations" on. */
@Composable
fun DiceBoard(modifier: Modifier = Modifier) {
    val s = Dice.shown ?: return
    var faces by remember(s.id) { mutableStateOf(s.dice.map { 1 + (it * 7) % s.sides }) }
    var turn by remember(s.id) { mutableStateOf(0f) }
    var rolling by remember(s.id) { mutableStateOf(true) }
    LaunchedEffect(s.id) {
        val r = java.util.Random()
        repeat(11) { i -> faces = s.dice.map { r.nextInt(s.sides) + 1 }; turn = (i * 47f) % 360f; delay(55) }
        faces = s.dice; turn = 0f; rolling = false
    }
    Row(modifier.clip(RoundedCornerShape(18.dp)).background(Ink.copy(alpha = 0.88f)).border(1.dp, Gold.copy(alpha = 0.55f), RoundedCornerShape(18.dp))
        .padding(horizontal = 16.dp, vertical = 12.dp), horizontalArrangement = Arrangement.spacedBy(14.dp), verticalAlignment = Alignment.CenterVertically) {
        faces.take(12).forEach { n ->
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Box(Modifier.size(52.dp).rotate(if (rolling) turn else 0f).clip(RoundedCornerShape(10.dp)).background(Color(0xFFF6EFDD))
                    .border(2.dp, GoldDeep, RoundedCornerShape(10.dp)), contentAlignment = Alignment.Center) {
                    if (s.sides == 6 && n <= 6) Pips(n) else Text(n.toString(), color = Ink, fontSize = 18.sp, fontWeight = FontWeight.Bold)
                }
                Text(n.toString(), color = if (rolling) Color(0xFFB8A88A) else GoldLight, fontSize = 34.sp, fontWeight = FontWeight.Bold)
            }
        }
        if (s.label.isNotEmpty() && !rolling) Text(s.label, color = GoldLight, fontSize = 26.sp)
    }
}

@Composable
private fun Pips(n: Int) {
    val on = when (n) { 1 -> setOf(4); 2 -> setOf(0, 8); 3 -> setOf(0, 4, 8); 4 -> setOf(0, 2, 6, 8); 5 -> setOf(0, 2, 4, 6, 8); else -> setOf(0, 2, 3, 5, 6, 8) }
    Column(Modifier.size(38.dp), verticalArrangement = Arrangement.SpaceBetween) {
        for (r in 0..2) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            for (c in 0..2) Box(Modifier.size(9.dp).clip(RoundedCornerShape(50)).background(if ((r * 3 + c) in on) Ink else Color.Transparent))
        }
    }
}


/** Echo's voice for dice calls, kept ON the tablet: each number/word is fetched from the Mac once, trimmed tight, and stored; a roll is
 *  then stitched together from stored pieces and plays at once. Words not stored yet are fetched together in parallel, once. */
object RollVoice {
    const val RATE = 24000
    private val mem = java.util.concurrent.ConcurrentHashMap<String, ByteArray>()
    private var dir: java.io.File? = null
    private val simple = Regex("""^(\d{1,3}|total|doubles|plus|minus)$""")

    fun init(ctx: Context) { dir = java.io.File(ctx.filesDir, "rollvoice").apply { mkdirs() } }
    private fun file(w: String) = dir?.let { java.io.File(it, "$w.pcm") }

    private fun tokens(line: String) = Regex("""[A-Za-z0-9]+""").findAll(line).map { it.value.lowercase() }.toList()
    fun composable(line: String) = tokens(line).let { it.isNotEmpty() && it.all { t -> simple.matches(t) } }

    private fun trim(pcm: ByteArray): ByteArray {
        val n = pcm.size / 2
        fun amp(i: Int) = kotlin.math.abs(((pcm[2 * i + 1].toInt() shl 8) or (pcm[2 * i].toInt() and 0xff)).toShort().toInt())
        var a = 0; while (a < n && amp(a) < 450) a++
        var b = n - 1; while (b > a && amp(b) < 450) b--
        if (a >= b) return pcm
        a = maxOf(0, a - RATE / 60); b = minOf(n - 1, b + RATE / 25)       // ~16 ms before, ~40 ms after
        return pcm.copyOfRange(a * 2, (b + 1) * 2)
    }

    private fun word(link: EchoLink, w: String): ByteArray? {
        mem[w]?.let { return it }
        file(w)?.takeIf { it.exists() && it.length() > 200 }?.let { f -> val b = f.readBytes(); mem[w] = b; return b }
        // Echo's voice varies take to take (0.3 to 0.9 s for the same number), and a stored take is reused for good: fetch three, keep the shortest clean one.
        var best: ByteArray? = null
        repeat(3) {
            try {
                link.ttsCall("$w.").execute().use { r ->
                    if (r.isSuccessful && (r.header("X-Sample-Rate")?.toIntOrNull() ?: RATE) == RATE) {
                        val b = trim(r.body!!.bytes())
                        if (b.size >= RATE / 4 * 2 && (best == null || b.size < best!!.size)) best = b      // at least 0.25 s: not an empty take
                    }
                }
            } catch (_: Exception) { }
        }
        return best?.also { mem[w] = it; try { file(w)?.writeBytes(it) } catch (_: Exception) { } }
    }

    /** One audio clip for a roll line like "3, 4. Total 7.", or null if anything couldn't be had (then the Mac says it the slow way). */
    suspend fun compose(link: EchoLink, line: String): ByteArray? {
        if (!composable(line)) return null
        val parts = tokens(line)
        val clips = coroutineScope { parts.distinct().map { w -> w to async(Dispatchers.IO) { word(link, w) } }.map { (w, d) -> w to d.await() } }.toMap()
        val gap = ByteArray(RATE / 1000 * 2 * 70)                            // 70 ms between words
        val out = java.io.ByteArrayOutputStream()
        parts.forEachIndexed { i, w -> val c = clips[w] ?: return null; if (i > 0) out.write(gap); out.write(c) }
        return out.toByteArray()
    }

    /** Fetch the numbers a game needs ahead of time (once; later sessions read them from the tablet). */
    suspend fun warm(link: EchoLink?) {
        if (link == null) return
        withContext(Dispatchers.IO) { (listOf("total", "doubles", "plus", "minus") + (1..20).map { it.toString() }).filter { mem[it] == null }.forEach { word(link, it) } }
    }
}
