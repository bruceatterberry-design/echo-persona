package com.echopersona.echo

import android.annotation.SuppressLint
import android.content.Intent
import android.net.Uri
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.ByteArrayInputStream
import kotlin.coroutines.resume

private val PPCream = Color(0xFFEEE6D6)
private val PPMuted = Color(0xFFA89F8F)
private val PPCardBg = Color(0xFF1A1611)
private val PPLine = Color(0xFF3A3020)
private val PPGood = Color(0xFF8FC98F)
private const val PLUGIN_HOST = "plugin.echo.local"

/**
 * The plugin pane: the SAME pane the weather card uses (to the right of Echo), showing a loaded plugin.
 *  - Card: "Active" badge, the plugin's title and intro, live lines it supplies, and its menu. Each item says what it is for and
 *    offers things to ask Echo (one tap sends them to Echo, who answers out loud).
 *  - Page: a menu item opens that feature of the plugin right here, with a return arrow at the BOTTOM that brings the card back.
 * Everything on the card and in the page comes from the plugin itself; the app only hosts it.
 */
/** What the app itself can do for a plugin page: let the person pick a picture, and go to one of the app's own screens (only Show Echo's camera). */
class PluginHost(val pick: ((JSONObject?) -> Unit) -> Unit = { it(null) }, val open: (String) -> Boolean = { false },
                 /** The Home plugin's Cat Roll / alerts: show these pictures over the whole tablet (json from the page); the second argument is called when the viewer closes. */
                 val viewPictures: (String, () -> Unit) -> Unit = { _, _ -> },
                 /** The Home plugin's live picture: show the live camera over the whole tablet (the app's own viewer); the argument is called when it closes. */
                 val viewLive: (() -> Unit) -> Unit = { })

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun PluginPane(link: EchoLink?, pluginId: String, talk: Talk, dismiss: () -> Unit, modifier: Modifier = Modifier, host: PluginHost = PluginHost(), startScreen: String = "") {
    val plugin = Plugins.running.firstOrNull { it.optString("id") == pluginId }
    var screen by remember(pluginId, startScreen) { mutableStateOf<String?>(startScreen.ifBlank { null }) }          // null = the card; Echo can open it straight onto a screen ("sim&model=birthday")
    val card = plugin?.optJSONObject("card") ?: JSONObject()
    val menu = jsonObjects(card.optJSONArray("menu"))
    var live by remember(pluginId) { mutableStateOf<List<String>>(emptyList()) }
    val openedAt = remember(pluginId) { System.currentTimeMillis() }
    LaunchedEffect(pluginId, plugin?.optString("version")) {
        val tool = card.optString("tool")
        if (link != null && tool.isNotBlank()) withContext(Dispatchers.IO) {
            try {
                val r = link.http.postJson("${link.base}/v1/plugins/$pluginId/call", JSONObject().put("tool", tool).put("args", JSONObject().put("format", "json")), link.session)
                val ls = JSONObject(r.optString("result")).optJSONArray("lines")
                live = (0 until (ls?.length() ?: 0)).map { ls!!.getString(it) }
            } catch (_: Exception) { }
        }
    }
    val shape = RoundedCornerShape(18.dp)
    Column(modifier.fillMaxHeight().padding(10.dp).clip(shape).background(Color(0xFF15110D)).border(1.dp, PPLine, shape).padding(14.dp)) {
        if (plugin == null) {
            Text("That plugin isn't active right now.", color = PPMuted, fontSize = 17.sp, modifier = Modifier.weight(1f))
        } else if (screen == null) {
            Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(Modifier.clip(RoundedCornerShape(20.dp)).background(Color(0xFF16241A)).border(1.dp, Color(0xFF3F5F3F), RoundedCornerShape(20.dp))
                    .padding(horizontal = 12.dp, vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.size(8.dp).clip(CircleShape).background(PPGood))
                    Text("  ACTIVE · LOADED AND RUNNING", color = PPGood, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 1.sp)
                }
                Text(card.optString("title").ifBlank { plugin.optString("name") }, color = Gold, fontSize = 26.sp)
                Text(card.optString("intro").ifBlank { plugin.optString("description") }, color = PPMuted, fontSize = 15.sp, lineHeight = 21.sp)
                val lines = jsonStrings(card.optJSONArray("lines")) + live
                if (lines.isNotEmpty()) Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(PPCardBg).border(1.dp, PPLine, RoundedCornerShape(14.dp)).padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(3.dp)) { lines.forEach { Text(it, color = PPCream, fontSize = 15.sp) } }
                Text("WHAT WOULD YOU LIKE TO DO?", color = GoldLight, fontSize = 12.sp, letterSpacing = 1.4.sp, modifier = Modifier.padding(top = 6.dp))
                menu.forEach { it ->
                    val suggest = jsonStrings(it.optJSONArray("suggest"))
                    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(PPCardBg).border(1.dp, PPLine, RoundedCornerShape(16.dp))) {
                        Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).clickable { if (plugin.optBoolean("has_ui")) screen = it.optString("screen") }.padding(14.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text(it.optString("label"), color = PPCream, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
                                if (it.optString("hint").isNotBlank()) Text(it.optString("hint"), color = PPMuted, fontSize = 14.sp, lineHeight = 19.sp)
                            }
                            Text("›", color = Gold, fontSize = 26.sp)
                        }
                        if (suggest.isNotEmpty()) Column(Modifier.padding(start = 14.dp, end = 14.dp, bottom = 12.dp)) {
                            Text("ASK ECHO", color = PPMuted, fontSize = 11.sp, letterSpacing = 1.2.sp, modifier = Modifier.padding(bottom = 6.dp))
                            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                suggest.forEach { s ->
                                    Text(s, color = PPCream, fontSize = 14.5.sp, modifier = Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(22.dp)).background(Color(0xFF241E15))
                                        .border(1.dp, PPLine, RoundedCornerShape(22.dp)).clickable { talk.asPlugin { talk.submit(s) } }.padding(horizontal = 14.dp, vertical = 11.dp))
                                }
                            }
                        }
                    }
                }
            }
            Button({ if (System.currentTimeMillis() - openedAt > 900) dismiss() }, Modifier.fillMaxWidth().padding(top = 10.dp).heightIn(min = 54.dp),
                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF2A241C), contentColor = PPCream)) { Text("Dismiss", fontSize = 18.sp) }
        } else {
            Box(Modifier.weight(1f).fillMaxWidth().clip(RoundedCornerShape(12.dp))) {
                PluginWeb(link, pluginId, plugin.optString("ui_entry").ifBlank { "ui/index.html" }, screen ?: "", talk, host, Modifier.fillMaxSize())
            }
            // the return arrow lives at the bottom of the page: one tap and the card is back, Echo still on the left
            Button({ screen = null }, Modifier.fillMaxWidth().padding(top = 10.dp).heightIn(min = 56.dp),
                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF2A241C), contentColor = Gold)) {
                Text("←  Back to the ${card.optString("title").ifBlank { plugin.optString("name") }} card", fontSize = 18.sp)
            }
        }
    }
}

private fun jsonStrings(a: org.json.JSONArray?): List<String> = (0 until (a?.length() ?: 0)).map { a!!.getString(it) }

/** Hosts a plugin's own page in a locked-down web view: it can only load that plugin's files (through Echo Link, with this device's key)
 *  and can only ask the app for the few things the SDK allows. No other address is reachable from it. */
@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun PluginWeb(link: EchoLink?, pid: String, entry: String, screen: String, talk: Talk, host: PluginHost, modifier: Modifier) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var confirm by remember { mutableStateOf<String?>(null) }
    var web by remember { mutableStateOf<WebView?>(null) }
    if (link == null) { Text("Echo can't be reached right now.", color = PPMuted, fontSize = 17.sp, modifier = modifier.padding(16.dp)); return }
    AndroidView(modifier = modifier, factory = { c ->
        WebView(c).apply {
            web = this
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.setSupportZoom(false)
            settings.cacheMode = WebSettings.LOAD_NO_CACHE
            settings.mediaPlaybackRequiresUserGesture = true
            setBackgroundColor(android.graphics.Color.TRANSPARENT)
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest) = true            // never navigates away
                override fun shouldInterceptRequest(v: WebView, r: WebResourceRequest): WebResourceResponse? = fetch(link, pid, r)
            }
            addJavascriptInterface(Bridge(link, pid, scope, { web }, talk, host) { url -> confirm = url }, "NTHost")
            loadUrl("https://$PLUGIN_HOST/api/plugins/$pid/ui/${entry.removePrefix("ui/")}" + if (screen.isNotBlank()) "#screen=$screen" else "")
        }
    }, onRelease = { it.removeJavascriptInterface("NTHost"); it.destroy(); web = null })
    confirm?.let { url ->
        androidx.compose.material3.AlertDialog(onDismissRequest = { confirm = null },
            title = { Text("Open this link?") }, text = { Text(url) },
            confirmButton = { androidx.compose.material3.TextButton({ confirm = null
                try { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } catch (_: Exception) { } }) { Text("Open in browser") } },
            dismissButton = { androidx.compose.material3.TextButton({ confirm = null }) { Text("Cancel") } })
    }
}

private val ALLOWED = Regex("^/api/plugins/(?:sdk\\.js|[a-z][a-z0-9-]{1,30}/ui/[A-Za-z0-9._/-]{1,120})$")
/** The carport camera pictures on the Home plugin's Cat Roll / Camera screens: plain .jpg names only, and only for the Home plugin (2026-11-16). */
private val CAMERA_IMAGE = Regex("^/api/watch/image/[A-Za-z0-9._-]{1,120}\\.jpg$")

/** Only this plugin's own files and the SDK (plus, for Home only, camera pictures), fetched through Echo Link with the device's key. Anything else gets a 403. */
private fun fetch(link: EchoLink, pid: String, r: WebResourceRequest): WebResourceResponse? {
    fun no() = WebResourceResponse("text/plain", "utf-8", 403, "Blocked", emptyMap(), ByteArrayInputStream(ByteArray(0)))
    val u = r.url
    val p = u.encodedPath ?: return no()
    val camera = pid == "home" && CAMERA_IMAGE.matches(p)
    if (u.host != PLUGIN_HOST || r.method != "GET" || !(ALLOWED.matches(p) || camera) || p.contains("..")) return no()
    if (!camera && !p.startsWith("/api/plugins/sdk.js") && !p.startsWith("/api/plugins/$pid/")) return no()
    val cam = if (camera) u.getQueryParameter("cam")?.takeIf { Regex("[a-z0-9]{1,12}").matches(it) } else null      // which camera the picture is from ("" = the front one); anything else is dropped
    val target = (if (camera) p.replaceFirst("/api/watch", "/v1/watch") else p.replaceFirst("/api/plugins", "/v1/plugins")) + (if (cam != null) "?cam=$cam" else "")
    return try {
        link.http.newCall(Request.Builder().url("${link.base}" + target).header("Authorization", "Bearer ${link.session}").build()).execute().use { resp ->
            val bytes = resp.body?.bytes() ?: ByteArray(0)
            val type = (resp.header("Content-Type") ?: "application/octet-stream")
            val headers = mutableMapOf<String, String>()
            resp.header("Content-Security-Policy")?.let { headers["Content-Security-Policy"] = it }
            WebResourceResponse(type.substringBefore(';'), "utf-8", resp.code, if (resp.isSuccessful) "OK" else "Error", headers, ByteArrayInputStream(bytes))
        }
    } catch (e: Exception) { WebResourceResponse("text/plain", "utf-8", 503, "Unavailable", emptyMap(), ByteArrayInputStream(ByteArray(0))) }
}

/** The app side of window.newtricks (renderer/newtricks-sdk.js): the same few requests the Mac page answers. */
private class Bridge(val link: EchoLink, val pid: String, val scope: CoroutineScope, val web: () -> WebView?, val talk: Talk, val host: PluginHost, val confirmOpen: (String) -> Unit) {
    private val JSONT = "application/json".toMediaType()
    private fun get(path: String) = link.http.newCall(Request.Builder().url(link.base + path).header("Authorization", "Bearer ${link.session}").build())
        .execute().use { check(it.isSuccessful) { "That didn't go through." }; it.body!!.string() }
    private fun send(method: String, path: String, body: JSONObject) = link.http.newCall(Request.Builder().url(link.base + path)
        .header("Authorization", "Bearer ${link.session}").method(method, body.toString().toRequestBody(JSONT)).build())
        .execute().use { check(it.isSuccessful) { "That didn't go through." }; it.body!!.string() }

    /** A plugin screen may open the phone's dialer or message app, but ONLY for a fixed list of crisis and help lines (never any other number),
     *  and only to the dialer / message screen with the number filled in: the person still presses Call or Send themselves. */
    private val HELP_LINES = setOf("988", "911", "741741", "838255", "18664887386", "678678", "18006624357", "18002221222", "18007997233", "88788")
    private fun helpLink(u: String): Boolean {
        val num = Regex("^(?:tel|sms):\\+?([0-9]{3,11})(?:\\?body=([A-Za-z0-9 %]{0,40}))?$").matchEntire(u)?.groupValues ?: return false
        if (num[1] !in HELP_LINES) return false
        val ctx = web()?.context ?: return false
        val body = Uri.decode(num[2])
        val intent = if (u.startsWith("tel:")) Intent(Intent.ACTION_DIAL, Uri.parse("tel:" + num[1]))
                     else Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:" + num[1])).putExtra("sms_body", body)
        if (intent.resolveActivity(ctx.packageManager) == null) return false      // a tablet with no phone or message app: the screen shows the number to read
        return try { ctx.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); true } catch (_: Exception) { false }
    }

    private val PHONE_PLUGINS = setOf("meal-planner")
    private fun phoneOk() { require(pid in PHONE_PLUGINS) { "This plugin may not ask Echo to make calls." } }
    private fun callId(m: JSONObject): String = m.optString("id").also { require(Regex("[0-9a-f]{12}").matches(it)) { "That is not a call." } }

    /** Only what the plugin's card allows: one of its suggestions or a phrase matching its `say` rules (same rule as the Mac). */
    private fun allowedSay(t: String): Boolean {
        val c = Plugins.running.firstOrNull { it.optString("id") == pid }?.optJSONObject("card") ?: return false
        val sug = jsonObjects(c.optJSONArray("menu")).flatMap { jsonStrings(it.optJSONArray("suggest")) }
        return t in sug || jsonStrings(c.optJSONArray("say")).any { Regex(it, RegexOption.IGNORE_CASE).matches(t.trim()) }
    }

    private suspend fun ask(text: String, pictures: List<String> = emptyList()): String = suspendCancellableCoroutine { cont ->
        talk.pluginReply = { r -> if (cont.isActive) cont.resume(r) }
        talk.pluginFail = { why -> if (cont.isActive) cont.resumeWith(Result.failure(IllegalStateException(why))) }
        cont.invokeOnCancellation { talk.pluginReply = null; talk.pluginFail = null }
        scope.launch(Dispatchers.Main) { talk.asPlugin { talk.send(text.take(1500), false, pictures, if (pictures.isEmpty()) "back" else "file") } }
    }

    /** The page asks for the live camera over the whole tablet (native stream, controls, snapshot, light). */
    @JavascriptInterface
    fun openLive() = openLiveCam("")

    /** Same, for a named camera ("" = the front one, "patio" ...). Anything that isn't a plain camera name is treated as the front camera. */
    @JavascriptInterface
    fun openLiveCam(cam: String) {
        CamSel.cam = if (Regex("[a-z0-9]{1,12}").matches(cam)) cam else ""
        scope.launch(Dispatchers.Main) { host.viewLive { web()?.evaluateJavascript("window.__refreshWatch&&window.__refreshWatch()", null) } }
    }

    /** The page is about to open the app's own Camera screen: show the same camera there. */
    @JavascriptInterface
    fun selectCamera(cam: String) { CamSel.cam = if (Regex("[a-z0-9]{1,12}").matches(cam)) cam else "" }

    /** The page asks for its pictures over the whole tablet (native viewer, pinch-zoom, Keep / Delete). When it closes the page is told to refresh itself. */
    @JavascriptInterface
    fun openPictures(json: String) {
        scope.launch(Dispatchers.Main) { host.viewPictures(json) { web()?.evaluateJavascript("window.__refreshWatch&&window.__refreshWatch()", null) } }
    }

    @JavascriptInterface
    fun post(json: String) {
        val m = try { JSONObject(json) } catch (_: Exception) { return }
        val id = m.optInt("id"); val op = m.optString("op")
        scope.launch(Dispatchers.IO) {
            var value: Any? = JSONObject.NULL; var error: String? = null
            try {
                value = when (op) {
                    "call" -> JSONObject(send("POST", "/v1/plugins/$pid/call", JSONObject().put("tool", m.optString("tool")).put("args", m.optJSONObject("args") ?: JSONObject()))).optString("result")
                    "store.all" -> JSONObject(get("/v1/plugins/$pid/store"))
                    "store.get" -> JSONObject(get("/v1/plugins/$pid/store")).opt(m.optString("key")) ?: JSONObject.NULL
                    "store.put" -> { send("PUT", "/v1/plugins/$pid/store/" + Uri.encode(m.optString("key")), JSONObject().put("value", m.opt("value") ?: JSONObject.NULL)); true }
                    // credentials (a plugin's account token): the page can hand one over, remove it, or ask if one is set. Never read it back.
                    "secret.set" -> { send("PUT", "/v1/plugins/$pid/secret/" + Uri.encode(m.optString("name")), JSONObject().put("value", m.optString("value"))); true }
                    "secret.clear" -> { send("DELETE", "/v1/plugins/$pid/secret/" + Uri.encode(m.optString("name")), JSONObject()); true }
                    "secret.has" -> JSONObject(get("/v1/plugins/$pid/secrets")).optJSONArray("set")?.let { a -> (0 until a.length()).any { i -> a.optString(i) == m.optString("name") } } ?: false
                    "image.pick" -> withContext(Dispatchers.Main) { suspendCancellableCoroutine<Any> { c -> host.pick { r -> if (c.isActive) c.resume(r ?: JSONObject.NULL) } } }
                    "app.open" -> withContext(Dispatchers.Main) { host.open(m.optString("target")) }
                    "tower" -> JSONObject(get("/v1/tower"))
                    "ask" -> ask(m.optString("text"), jsonStrings(m.optJSONArray("images")).take(3))
                    "ask.full" -> { val r = ask(m.optString("text"), jsonStrings(m.optJSONArray("images")).take(3)); val src = org.json.JSONArray()
                        talk.pluginSources?.let { a -> for (i in 0 until minOf(a.length(), 12)) a.optJSONObject(i)?.let { o -> src.put(JSONObject().put("title", o.optString("title", o.optString("url")).take(200)).put("url", o.optString("url"))) } }
                        JSONObject().put("text", r).put("sources", src) }
                    "settings" -> false      // that is a Mac setting
                    "save" -> JSONObject().put("error", "Saving files works on the Mac for now.")
                    "speak" -> true      // the tablet already reads an answer to a plugin screen aloud as it arrives (Talk), so there is nothing more to do
                    "say" -> { val t = m.optString("text").take(500); if (!allowedSay(t)) throw IllegalArgumentException("That isn't something this plugin may say to Echo."); withContext(Dispatchers.Main) { talk.asPlugin { talk.submit(t) } }; true }
                    "open" -> { val u = m.optString("url"); if (u.startsWith("https://")) { withContext(Dispatchers.Main) { confirmOpen(u) }; true }
                        else if (u.startsWith("tel:") || u.startsWith("sms:")) withContext(Dispatchers.Main) { helpLink(u) } else false }
                    // a store stock check (Meal Planner): Echo Link only phones its approved stores and only for the owner's devices; the page shows him the exact words first
                    "phone.plan" -> { phoneOk(); JSONObject(send("POST", "/v1/echocall/stock/plan", JSONObject().put("number", m.optString("number")).put("items", m.optJSONArray("items") ?: org.json.JSONArray()))) }
                    "phone.start" -> { phoneOk(); JSONObject(send("POST", "/v1/echocall/${callId(m)}/start", JSONObject().put("approved", true))) }
                    "phone.status" -> { phoneOk(); JSONObject(get("/v1/echocall/${callId(m)}")) }
                    "phone.end" -> { phoneOk(); JSONObject(send("POST", "/v1/echocall/${callId(m)}/end", JSONObject())) }
                    "theme" -> JSONObject().put("dark", true)
                    else -> throw IllegalArgumentException("Unknown request.")
                }
            } catch (e: Exception) { error = e.message ?: "Failed." }
            val reply = JSONObject().put("newtricks", 1).put("id", id)
            if (error != null) reply.put("error", error) else reply.put("value", value)
            withContext(Dispatchers.Main) { web()?.evaluateJavascript("window.__ntReply(" + JSONObject.quote(reply.toString()) + ")", null) }
        }
    }
}
