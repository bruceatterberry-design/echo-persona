package com.echopersona.echo

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/** Where Show Echo's pictures come from (the camera screen); null when the camera is off. */
interface Frames {
    val camera: String                     // "back" (what the owner sees) or "front" (the owner)
    fun jpeg(maxSide: Int): String?        // base64 JPEG of what the camera sees right now
}

/** One conversation with Echo, shared by the presence screen and Show Echo: listen → speech to text on the Mac →
 *  Echo's reply streamed in, spoken sentence by sentence; tap while he talks to interrupt. */
class Talk(private val link: () -> EchoLink?) {
    private companion object { const val HOLD_AFTER = 2 }          // sentences spoken as they stream before a still-growing answer counts as long
    val rec = Recorder()
    val speaker = Speaker(link)
    // Speaking while Echo is still writing makes the voice slower than real time (the voice and the model share the GPU), which is the stutter.
    // So: a short answer is spoken as it streams (fast), but once two sentences are out and he is STILL writing, the answer is long: the rest
    // is held and spoken smoothly when he has finished. A plugin page's question holds from the start (its page shows the answer only at the end).
    private val held = mutableListOf<String>()
    @Volatile private var holdSpeech = false
    private var spokenNow = 0
    private val sentences = Sentences { s ->
        if (holdSpeech) synchronized(held) { held.add(s) }
        else { speaker.say(s); if (++spokenNow >= HOLD_AFTER && waiting) holdSpeech = true }
    }
    private fun release() {
        holdSpeech = false
        val h = synchronized(held) { held.toList().also { held.clear() } }
        h.forEach { speaker.say(it) }
    }
    private fun dropHeld() { synchronized(held) { held.clear() }; holdSpeech = false; spokenNow = 0 }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    var listening by mutableStateOf(false); private set
    /** Hands-free follow-ups, like the Mac's conversation mode: after Echo has finished answering he listens again (up to 20 s) so a follow-up needs no tap.
     *  It ends when he says "that's all", goodbye, stop listening or never mind (the Mac decides what counts), after 20 s of nothing, or on a long press of the ring. */
    var conversing by mutableStateOf(false); private set
    var endAfterReply by mutableStateOf(false); private set
    @Volatile var onCall = false                  // Echo is on a phone call: the tablet's mic stays shut
    @Volatile var typing = false                  // the keyboard is open: never start listening on his own then
    private var blanks = 0
    private var askedFollow = false                  // Echo just asked a question: the follow-up listens longer (30 s, like the Mac) before giving up
    fun endConversation(why: String = "") { conversing = false; endAfterReply = false; blanks = 0; if (why.isNotBlank()) note = why }
    var waiting by mutableStateOf(false)
    /** Mute button: Echo's voice is silenced on this tablet until it is tapped again. */
    var muted by mutableStateOf(false)
    fun muteVoice(on: Boolean) { muted = on; speaker.muted = on; if (on) { speaker.stop(); sentences.reset(); dropHeld() } }
    /** Stop button: tell the Mac to stop working on this message and forget it, silence Echo, and clear what is on screen. */
    fun stopAll() {
        link()?.sayJson(JSONObject().put("type", "stop"))
        endConversation()      // 11-14: Stop also ends hands-free follow-ups, or Echo kept listening and asking more
        clearWork()
    }
    private fun clearWork() {
        speaker.stop(); sentences.reset(); dropHeld(); waiting = false; gotDelta = false; endAfterReply = false
        you = ""; echo = ""; note = ""; errands.clear(); toRead = emptyList()
        pluginFail?.let { cb -> pluginFail = null; pluginReply = null; cb("Stopped.") }
    }
    var interrupted by mutableStateOf(false)
    var you by mutableStateOf("")
    var echo by mutableStateOf("")
    var note by mutableStateOf("")
    var alert by mutableStateOf<JSONObject?>(null)          // the latest plugin alert, shown as a banner until tapped or 30 seconds pass
    var expr by mutableStateOf("neutral")
    var frames: Frames? = null
    var doc by mutableStateOf<Pair<String, String>?>(null)    // "Ask Echo about this": (document id, name)
    var task by mutableStateOf<Pair<String, String>?>(null)   // calls & texts: (call_prep|after_call|text_draft, name)
    var intercept: ((String) -> Boolean)? = null               // "call the loved one" / "text the loved one …" handled on the device
    // Documents Echo makes for the loved one (core/chatdoc.py): "creating" dialog, full-screen preview, saved dialog, "what to change?"
    var docStarted by mutableStateOf<JSONObject?>(null)
    var docPreview by mutableStateOf<JSONObject?>(null)
    var docSaved by mutableStateOf<JSONObject?>(null)
    var docEdit by mutableStateOf<JSONObject?>(null)          // saved because the loved one chose "Edit": opens in Google Docs / Sheets right away
    var docDiscarded by mutableStateOf<String?>(null)
    var docNotice by mutableStateOf("")
    var docSaving by mutableStateOf(false)
    fun docSend(o: JSONObject) { link()?.sayJson(o) }
    val searches = androidx.compose.runtime.mutableStateListOf<String>()      // this person's past searches, newest first (the History bar)
    val errands = androidx.compose.runtime.mutableStateListOf<Errand>()   // prepared by Echo, waiting for Approve
    var onReply: ((String) -> Unit)? = null                   // "Echo joins in" keeps its own transcript
    var pluginReply: ((String) -> Unit)? = null               // a plugin page asked Echo something: it gets his next reply (once)
    var pluginFail: ((String) -> Unit)? = null                // ... or the reason Echo couldn't answer
    @Volatile var pluginSources: org.json.JSONArray? = null   // the web pages Echo used for a plugin's question (sent just before his reply)
    private var gotDelta = false
    private var toRead: List<Errand> = emptyList()
    var user = "owner"

    /** the owner's wording for handing over an approval (same as core/errands.approve_line on the Mac). */
    fun approveLine(kind: String = "text"): String {
        val (name, pos) = if (user == "loved_one") "the loved one" to "her" else "the owner" to "his"
        return if (kind == "call") "$name, tap Approve on the card that appears and I'll place the call from $pos phone."
        else "$name, tap Approve on the card that appears for the message to send from $pos phone. Here is the text of " +
            "what I'm sending for you to review before approval:"
    }
    private var collecting: Job? = null

    fun attach(lk: EchoLink?) {
        collecting?.cancel()
        lk ?: return
        collecting = scope.launch {
            lk.events.collect { m ->
                when (m.optString("type")) {
                    "stopped" -> clearWork()
                    "state" -> if (m.optString("state") == "thinking") waiting = true else if (m.optString("state") == "idle") waiting = false
                    "delta" -> {
                        if (!gotDelta) { echo = ""; gotDelta = true }
                        echo += m.optString("text"); sentences.add(m.optString("text"))
                        m.optString("expression").takeIf { it.isNotBlank() }?.let { expr = it }
                    }
                    "reply" -> {
                        release()                                             // he has finished writing: speak whatever was held
                        waiting = false                                       // 11-12 (the owner: Bible verses cut off): a whole reply that arrives at once (a plugin's fast answer) must not count as "still writing",
                        if (gotDelta) sentences.finish() else { sentences.add(m.optString("text") + " "); sentences.finish() }   // or its phrases after the second were held and then thrown away
                        release()                                             // and anything held while the last piece was split goes out now, in order
                        echo = m.optString("text"); gotDelta = false; waiting = false
                        // 2026-11-19 (the owner: the tablet should listen like the Mac): when Echo's reply asks him something, keep listening for the answer
                        // without a tap, even if the question was typed or dictated (the keyboard's mic button) and even if no conversation was running.
                        // Not on a call, not for a plugin page's question, and never when he just said "that's all".
                        val head = echo.split(Regex("\\n?\\s*Sources?:", RegexOption.IGNORE_CASE))[0].trim()
                        if (pluginReply == null && !onCall && !endAfterReply && Regex("""\?["')\]\s]*$""").containsMatchIn(head)) {
                            conversing = true; blanks = 0; askedFollow = true
                        }
                        // The message Echo just read out in quotes IS the text: the card takes those exact words
                        val quoted = Regex("[\"“]([^\"”]{15,})[\"”]").findAll(echo).map { it.groupValues[1].trim() }.lastOrNull()
                        val ti = errands.indexOfFirst { it.kind == "text" }
                        if (quoted != null && ti >= 0) {
                            errands[ti] = errands[ti].copy(body = quoted); toRead = emptyList()
                        }
                        if (toRead.isNotEmpty()) {          // the owner hears the exact words before the Approve box shows
                            val line = toRead.joinToString(" ") { e ->
                                val who = e.who?.let { Phonebook.greetName(it.name).ifBlank { it.name } } ?: e.to
                                "${approveLine()} ${e.body}" }
                            echo = (echo + "\n\n" + line).trim(); speaker.say(line); toRead = emptyList()
                        }
                        onReply?.invoke(echo)
                        pluginReply?.let { cb -> pluginReply = null; pluginFail = null; cb(echo) }
                        m.optString("expression").takeIf { it.isNotBlank() }?.let { expr = it }
                    }
                    "error" -> { dropHeld(); note = m.optString("text"); waiting = false; pluginFail?.let { cb -> pluginFail = null; pluginReply = null; cb(m.optString("message").ifBlank { m.optString("text") }.ifBlank { "Echo couldn't answer that." }) } }
                    "alert" -> { alert = m; speaker.say(m.optString("title") + ". " + m.optString("text").take(160))      // a plugin alert (important email, a text, an event starting): banner + spoken
                        android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({ if (alert === m) alert = null }, 30000) }
                    "sources" -> if (pluginReply != null) pluginSources = m.optJSONArray("sources")
                    "panel" -> if (pluginReply == null) onPanel?.invoke(m)          // while a plugin page waits for an answer, no side window may replace its pane
                    // a photo Echo puts on screen ("Here it is.") / puts away: the side window shows / closes it
                    "photo" -> if (pluginReply == null) Regex("([0-9a-f]{16})\\.jpg").find(m.optString("url"))?.let { p ->
                        onPanel?.invoke(JSONObject().put("kind", "photo").put("id", p.groupValues[1])) }
                    "photo_close" -> onPanel?.invoke(JSONObject().put("kind", "photo_close"))
                    "doc_started" -> { docStarted = m; docNotice = "" }
                    "doc_preview" -> { docPreview = m; docStarted = null; docSaving = false }
                    "doc_saved" -> { if (m.optBoolean("edit")) docEdit = m else docSaved = m; docPreview = null; docStarted = null; docSaving = false; docNotice = "" }
                    "doc_discarded" -> { docPreview = null; docSaving = false; docDiscarded = m.optString("id") }
                    "doc_notice" -> docNotice = m.optString("text")
                    "doc_error" -> { docNotice = m.optString("text"); docSaving = false; docStarted = null }
                    "search_history" -> {
                        val items = m.optJSONArray("items")
                        searches.clear()
                        if (items != null) for (i in 0 until items.length()) items.optJSONObject(i)?.optString("q")?.takeIf { it.isNotBlank() }?.let { searches.add(it) }
                    }
                    "errands" -> {
                        errands.clear(); jsonObjects(m.optJSONArray("items")).forEach { errands.add(Errand.from(it)) }
                        toRead = errands.filter { it.kind == "text" && it.body.isNotBlank() }    // read out after the reply
                    }
                }
            }
        }
    }

    var onAsk: ((String) -> Unit)? = null                       // the side window: weather, calendar, photos
    var onPanel: ((JSONObject) -> Unit)? = null                 // ... and the websites Echo used

    fun send(text: String, voice: Boolean, pictures: List<String> = emptyList(), camera: String = "back") {
        you = text; echo = ""; note = ""; gotDelta = false; waiting = true; sentences.reset(); pluginSources = null; dropHeld(); holdSpeech = fromPlugin
        if (!fromPlugin) onAsk?.invoke(text)          // the side window (weather, photos...) follows what he asks, but not what a plugin page sends
        val m = JSONObject().put("text", text).put("how", if (voice) "voice" else "typed")
        if (pictures.isNotEmpty()) m.put("images", JSONArray(pictures)).put("camera", camera)
        doc?.let { m.put("doc", it.first) }
        task?.let { m.put("task", JSONObject().put("kind", it.first).put("who", it.second)) }
        link()?.sayJson(m)
    }

    /** "Watch what happens…": several pictures over the time he spoke; otherwise one sharp picture at the end. */
    private fun wantsMotion(text: String) = Regex("""\b(watch|happens?|happening|moving|moves|when I (turn|press|push|start|switch|open|pull)|keeps?|sequence)\b""",
        RegexOption.IGNORE_CASE).containsMatchIn(text)

    fun listen(follow: Boolean = false, onNoMic: () -> Unit) {
        if (onCall) { note = "Echo is on a call. I'll listen when it ends."; return }
        listening = true; note = ""
        val longWait = askedFollow; askedFollow = false
        if (!follow) { conversing = true; endAfterReply = false; blanks = 0 }     // a tap begins (or restarts) the conversation
        val cam = frames
        val during = mutableListOf<String>()
        val shooter = cam?.let { f -> scope.launch(Dispatchers.Default) {
            while (true) { f.jpeg(512)?.let { synchronized(during) { during += it } }; delay(1000) }
        } }
        rec.record(quietLimitMs = if (Dice.inGame) 700 else 4000,   // 11-16 the owner: 1 s shorter (was 5 s) for smoother flow; 11-14: wait for a real pause before taking it as the end of what he said
             noSpeechMs = if (follow) (if (longWait) 33000 else 13000) else 30000) { wav ->        // follow-up: 10 s of nothing ends it (shortened 11-12 at the owner request)      // during a dice game a short pause ends the command
            scope.launch {
                shooter?.cancel()
                if (wav == null) { listening = false; conversing = false; note = "The microphone couldn't start."; onNoMic(); return@launch }
                if (wav.size <= 44) { listening = false; if (follow) endConversation("I'll stop listening for now. Tap when you want me.") else { conversing = false; note = "I didn't hear anything. Tap and talk." }; return@launch }
                val last = cam?.let { f -> withContext(Dispatchers.Default) { f.jpeg(768) } }   // what's in view as he finishes
                var asked = false
                var text = withContext(Dispatchers.IO) {
                    if (follow) link()?.sttConvo(wav)?.let { r -> asked = r.third; r.first } else link()?.stt(wav)
                }?.let { Phonebook.align(it) }   // names as in his contacts
                // Active listening for texts: people pause while they work out the words, so for a text Echo keeps the
                // mic open and adds on what comes next, until a long quiet (or a tap on the ring).
                var rounds = 0
                while (!text.isNullOrBlank() && dictating(text) && rounds < 6 && !stopDictation) {
                    rounds++; you = text; note = "I'm listening… keep going. (Tap the ring when you're done.)"
                    val more = recordOnce(quietLimitMs = 2000, noSpeechMs = 3000) ?: break
                    if (more.size <= 44 || stopDictation && more.size < 16000) break
                    val add = withContext(Dispatchers.IO) { link()?.stt(more) }?.let { Phonebook.align(it) }
                    if (add.isNullOrBlank()) break
                    text = text.trimEnd() + " " + add.trim()
                }
                stopDictation = false; listening = false; note = ""
                waiting = true
                if (text.isNullOrBlank()) {
                    waiting = false
                    if (follow) { if (++blanks >= 2) endConversation("I'll stop listening for now. Tap when you want me.") }      // noise or silence: listen once more, then stop
                    else { conversing = false; note = "I didn't catch that. Tap and try again." }
                    return@launch
                }
                blanks = 0
                if (asked) endAfterReply = true                           // "that's all": let him say goodbye, then stop
                if (intercept?.invoke(text) == true) { waiting = false; you = text; echo = ""; return@launch }
                val pics = when {
                    cam == null -> emptyList()
                    wantsMotion(text) -> synchronized(during) { pick(during, 2) } + listOfNotNull(last)
                    else -> listOfNotNull(last)
                }
                send(text, true, pics, cam?.camera ?: "back")
            }
        }
    }

    @Volatile private var stopDictation = false

    /** A text being dictated: "send a text to the loved one saying…", "text Riley that…", "tell her…". */
    private fun dictating(t: String) = Regex("\\b(?:text|message|texts|tell (?:her|him|them)|let (?:her|him|them) know)\\b", RegexOption.IGNORE_CASE)
        .containsMatchIn(t) && !Regex("^(?:what|did|when|who|has|have|why|how|is|was|does)\\b", RegexOption.IGNORE_CASE).containsMatchIn(t.trim())

    private suspend fun recordOnce(quietLimitMs: Int, noSpeechMs: Int): ByteArray? =
        kotlinx.coroutines.suspendCancellableCoroutine { k -> rec.record(quietLimitMs, noSpeechMs) { w -> if (k.isActive) k.resumeWith(Result.success(w)) } }

    private fun pick(xs: List<String>, n: Int): List<String> =
        if (xs.size <= n) xs else (0 until n).map { xs[it * (xs.size - 1) / maxOf(1, n)] }

    fun finishListening() { if (you.isNotBlank() && note.startsWith("I'm listening")) stopDictation = true; rec.finish() }

    fun interrupt() { speaker.stop(); sentences.reset(); dropHeld(); interrupted = true; scope.launch { delay(500); interrupted = false } }

    /** Speech to text on the Mac, with who spoke (from the voice: "owner" or "unknown"). */
    fun sttWho(wav: ByteArray): Pair<String, String>? = link()?.sttFull(wav)

    /** "Echo joins in": the recent room conversation goes with the line said to Echo; the Mac keeps none of it. */
    fun sendGroup(text: String, lines: List<Line>, with: String, asker: String) {
        you = text; echo = ""; note = ""; gotDelta = false; waiting = true; sentences.reset(); dropHeld()
        val g = JSONObject().put("with", with).put("asker", asker)
            .put("lines", JSONArray(lines.map { JSONObject().put("who", it.who).put("text", it.text) }))
        link()?.sayJson(JSONObject().put("text", text).put("how", "voice").put("group", g))
    }

    /** True while a plugin page's message is being sent: it must not open the weather/photo/calendar side windows (they would replace the plugin's pane). */
    @Volatile var fromPlugin = false
    fun <T> asPlugin(block: () -> T): T { fromPlugin = true; try { return block() } finally { fromPlugin = false } }

    /** Typed messages: "text the loved one …" is handled on the device too. */
    /** The History bar's "Clear history": Echo forgets this person's past searches (saved answers stay, so re-asking is still quick). */
    fun clearSearches() { searches.clear(); link()?.sayJson(JSONObject().put("type", "clear_search_history")) }

    fun submit(text: String) { if (intercept?.invoke(text) == true) { you = text; echo = "" } else send(text, false) }

    /** Show Echo's "Look" button: one picture, no words needed. */
    fun look() {
        val f = frames ?: return
        scope.launch {
            val p = withContext(Dispatchers.Default) { f.jpeg(768) } ?: return@launch
            send(if (f.camera == "front") "Look at me." else "Look at this.", false, listOf(p), f.camera)
        }
    }

    fun presence(conn: Conn, speaking: Boolean): Presence = when {
        conn == Conn.RECONNECTING || conn == Conn.CONNECTING -> Presence.RECONNECTING
        conn != Conn.CONNECTED -> Presence.DISCONNECTED
        interrupted -> Presence.INTERRUPTED
        listening -> Presence.LISTENING
        speaking -> Presence.SPEAKING
        waiting -> Presence.THINKING
        else -> Presence.IDLE
    }
}
