package com.echopersona.echo

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

// The four menus that were labels only: Memories, Discoveries, Notifications, Echo's World. Read-only views of what Echo already has
// (echolink/world.py on the Mac); the only action is Approve / Reject on a dream proposal. Each screen asks the Mac, which also
// checks that this device is allowed the feature, so a feature switched off for one person is gone from that tablet.

private val MCream = Color(0xFFEEE6D6)
private val MMuted = Color(0xFFA89F8F)
private val MCard = Color(0xFF1A1611)
private val MLine = Color(0xFF3A3020)
private val MWarn = Color(0xFFE0B060)

private suspend fun EchoLink.fetch(path: String): JSONObject? = withContext(Dispatchers.IO) {
    try { http.getJson("$base$path", session) } catch (_: Exception) { null }
}

private fun JSONArray?.objs(): List<JSONObject> = (0 until (this?.length() ?: 0)).map { this!!.getJSONObject(it) }

@Composable
private fun Panel(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) = Column(
    modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(MCard).border(1.dp, MLine, RoundedCornerShape(14.dp)).padding(16.dp),
    content = content)

@Composable private fun Title(t: String) = Text(t, color = Gold, fontSize = 13.sp, letterSpacing = 2.sp, modifier = Modifier.padding(top = 18.dp, bottom = 8.dp))
@Composable private fun Note(t: String) = Text(t, color = MMuted, fontSize = 16.sp, modifier = Modifier.padding(vertical = 8.dp))

@Composable
fun MemoriesScreen(link: EchoLink?, conn: Conn) {
    var q by remember { mutableStateOf("") }
    var rows by remember { mutableStateOf<List<JSONObject>?>(null) }
    var total by remember { mutableStateOf(0) }
    LaunchedEffect(q, conn) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        delay(350)                                         // let the typing settle before asking
        link.fetch("/v1/memories?limit=40&q=" + java.net.URLEncoder.encode(q, "UTF-8"))?.let { rows = it.optJSONArray("memories").objs(); total = it.optInt("total") }
    }
    Column(Modifier.fillMaxSize().padding(horizontal = 24.dp)) {
        OutlinedTextField(q, { q = it }, singleLine = true, label = { Text("Search what Echo remembers") },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search), modifier = Modifier.fillMaxWidth().padding(top = 16.dp))
        Text(if (rows == null) "Looking…" else "${rows!!.size} shown · $total memories in all", color = MMuted, fontSize = 14.sp, modifier = Modifier.padding(vertical = 8.dp))
        LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
            items(rows ?: emptyList()) { m ->
                Panel {
                    Text(m.optString("text"), color = MCream, fontSize = 18.sp)
                    val meta = listOf(m.optString("when"), m.optString("people"), m.optString("place")).filter { it.isNotBlank() }.joinToString(" · ")
                    if (meta.isNotBlank()) Text(meta, color = MMuted, fontSize = 14.sp, modifier = Modifier.padding(top = 6.dp))
                }
            }
        }
        if (rows?.isEmpty() == true) Note("Nothing matches that.")
        if (conn != Conn.CONNECTED && rows == null) Note("Echo can't be reached right now.")
    }
}

@Composable
fun DiscoveriesScreen(link: EchoLink?, conn: Conn) {
    var pending by remember { mutableStateOf<List<JSONObject>?>(null) }
    var learned by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var msg by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf("") }
    var refresh by remember { mutableStateOf(0) }
    LaunchedEffect(conn, refresh) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        link.fetch("/v1/discoveries")?.let { pending = it.optJSONArray("pending").objs(); learned = it.optJSONArray("learned").objs() }
    }
    val scope = rememberCoroutineScope()
    fun decide(id: String, what: String) {
        if (busy.isNotEmpty()) return
        busy = id; msg = ""
        scope.launch(Dispatchers.IO) {
            val ok = try { link?.let { it.http.postJson("${it.base}/v1/discoveries/$id/$what", JSONObject(), it.session) }; true } catch (e: Exception) { false }
            withContext(Dispatchers.Main) {
                busy = ""
                if (ok) refresh++ else msg = "That didn't go through. Echo's dream helper may be busy: try again in a moment."
            }
        }
    }
    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 24.dp), verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 28.dp)) {
        item { Title("WAITING FOR YOU") }
        if (pending == null) item { Note(if (conn == Conn.CONNECTED) "Looking…" else "Echo can't be reached right now.") }
        else if (pending!!.isEmpty()) item { Note("Nothing is waiting. Echo will tell you when his dreaming finds something.") }
        items(pending ?: emptyList()) { p ->
            Panel {
                Text(p.optString("kind").uppercase(), color = Gold, fontSize = 12.sp, letterSpacing = 1.5.sp)
                Text(p.optString("text"), color = MCream, fontSize = 18.sp, modifier = Modifier.padding(top = 6.dp))
                if (p.optString("why").isNotBlank()) Text(p.optString("why"), color = MMuted, fontSize = 15.sp, modifier = Modifier.padding(top = 6.dp))
                if (p.optString("held").isNotBlank()) Text("Held by the date check: " + p.optString("held"), color = MWarn, fontSize = 15.sp, modifier = Modifier.padding(top = 6.dp))
                if (p.optBoolean("protected")) Text("Needs extra care.", color = MWarn, fontSize = 15.sp, modifier = Modifier.padding(top = 6.dp))
                Row(Modifier.padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    val id = p.optString("id")
                    Button({ decide(id, "approve") }, enabled = busy.isEmpty(), shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = Gold, contentColor = Ink)) { Text("Approve", fontSize = 16.sp) }
                    OutlinedButton({ decide(id, "reject") }, enabled = busy.isEmpty(), shape = RoundedCornerShape(12.dp)) { Text("Reject", color = MCream, fontSize = 16.sp) }
                }
            }
        }
        if (msg.isNotBlank()) item { Note(msg) }
        if (learned.isNotEmpty()) item { Title("WHAT ECHO LEARNED") }
        items(learned) { x -> Panel { Text(x.optString("text"), color = MCream, fontSize = 16.sp); Text(x.optString("kind") + (x.optString("by").takeIf { it.isNotBlank() }?.let { " · by $it" } ?: ""), color = MMuted, fontSize = 13.sp, modifier = Modifier.padding(top = 4.dp)) } }
    }
}

/** Clears what the Notifications menu is showing (the Mac remembers it per person). Used by the button and by "clear my notifications". */
suspend fun clearNotifications(link: EchoLink?): Boolean = withContext(Dispatchers.IO) {
    try { link?.let { it.http.postJson("${it.base}/v1/notifications/clear", JSONObject(), it.session) }; link != null } catch (e: Exception) { false }
}

@Composable
fun NotificationsScreen(link: EchoLink?, conn: Conn, go: (String) -> Unit) {
    var items by remember { mutableStateOf<List<JSONObject>?>(null) }
    var refresh by remember { mutableStateOf(0) }
    var msg by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()
    LaunchedEffect(conn, refresh) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        while (true) {
            link.fetch("/v1/notifications")?.let { items = it.optJSONArray("items").objs() }
            delay(30_000)
        }
    }
    Column(Modifier.fillMaxSize()) {
        LazyColumn(Modifier.weight(1f).fillMaxWidth().padding(horizontal = 24.dp), verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(top = 12.dp, bottom = 12.dp)) {
            if (items == null) item { Note(if (conn == Conn.CONNECTED) "Looking…" else "Echo can't be reached right now.") }
            else if (items!!.isEmpty()) item { Note("Nothing needs you right now.") }
            items(items ?: emptyList()) { n ->
                val to = n.optString("to")
                Panel(Modifier.clickable(enabled = to.isNotBlank()) { go(to) }) {
                    Text(n.optString("title"), color = if (n.optString("kind") == "held") MWarn else Gold, fontSize = 14.sp, letterSpacing = 1.sp)
                    Text(n.optString("detail"), color = MCream, fontSize = 18.sp, modifier = Modifier.padding(top = 4.dp))
                }
            }
        }
        if (msg.isNotBlank()) Text(msg, color = MMuted, fontSize = 15.sp, modifier = Modifier.padding(horizontal = 24.dp, vertical = 4.dp))
        Button({
            scope.launch {
                if (clearNotifications(link)) { items = emptyList(); msg = ""; refresh++ } else msg = "That didn't go through. Try again in a moment."
            }
        }, enabled = conn == Conn.CONNECTED && !items.isNullOrEmpty(), shape = RoundedCornerShape(12.dp),
            colors = ButtonDefaults.buttonColors(containerColor = Gold, contentColor = Ink),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 12.dp).height(52.dp)) { Text("Clear notifications", fontSize = 17.sp) }
    }
}

@Composable
fun WorldScreen(link: EchoLink?, conn: Conn) {
    var w by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(conn) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        while (true) { link.fetch("/v1/world")?.let { w = it }; delay(120_000) }
    }
    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 24.dp), verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 28.dp)) {
        val j = w
        if (j == null) { item { Note(if (conn == Conn.CONNECTED) "Looking…" else "Echo can't be reached right now.") }; return@LazyColumn }
        val wx = j.optJSONObject("weather")
        val now = wx?.optJSONObject("now")
        if (now != null) {
            item { Title("TODAY") }
            item {
                Panel {
                    Text("${now.optInt("temp")}°  ${now.optString("sky")}", color = MCream, fontSize = 34.sp)
                    Text("${wx.optString("place")} · feels like ${now.optInt("feels")}° · wind ${now.optInt("wind")} mph · humidity ${now.optInt("humidity")}%", color = MMuted, fontSize = 15.sp)
                    val days = wx.optJSONArray("days").objs().take(5)
                    Row(Modifier.padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(18.dp)) {
                        days.forEach { d -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(d.optString("day"), color = MMuted, fontSize = 14.sp)
                            Text("${d.optInt("hi")}° / ${d.optInt("lo")}°", color = MCream, fontSize = 16.sp)
                            Text(d.optString("sky"), color = MMuted, fontSize = 12.sp) } }
                    }
                }
            }
        }
        val photos = j.optJSONArray("photos").objs()
        if (photos.isNotEmpty()) {
            item { Title("PHOTOS ECHO REMEMBERS") }
            item {
                LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(photos) { p ->
                        val img = rememberPhoto(link, p.optString("id"))
                        Box(Modifier.size(150.dp).clip(RoundedCornerShape(12.dp)).background(MCard)) {
                            if (img != null) Image(img, p.optString("caption"), Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
                        }
                    }
                }
            }
        }
        val keeping = j.optJSONArray("keeping").objs()
        item { Title("WHAT ECHO IS KEEPING IN MIND") }
        if (keeping.isEmpty()) item { Note("Nothing open right now.") }
        items(keeping) { g -> Panel { Text(g.optString("text"), color = MCream, fontSize = 18.sp); Text(g.optString("kind"), color = MMuted, fontSize = 13.sp, modifier = Modifier.padding(top = 4.dp)) } }
    }
}


/** NewTricks: Echo's plugins from the owner's GitHub repo. Running ones first (with what they do), then every available one with Load / Offload. */
@Composable
fun NewTricksScreen(link: EchoLink?, conn: Conn, onLoaded: (String) -> Unit = {}) {
    var v by remember { mutableStateOf<JSONObject?>(null) }
    var busy by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf("") }
    var open by remember { mutableStateOf(setOf<String>()) }
    fun flip(id: String) { open = if (id in open) open - id else open + id }
    val scope = rememberCoroutineScope()
    // 11-12 (the owner: unloading didn't always work): the repository read that runs when this screen opens takes many seconds and used to lock every button
    // (and ignore taps on Offload). Now a read never blocks a load/offload, a late answer from an older request is thrown away, and if a change
    // gets no answer the screen asks the Mac what is really running instead of pretending nothing happened.
    var seq by remember { mutableStateOf(0) }
    fun call(path: String, method: String, id: String) {
        val reading = method == "GET" || path.endsWith("/refresh")
        if (link == null || (!reading && busy.isNotEmpty())) return
        if (!reading) { busy = id; msg = if (path.endsWith("/load")) "Loading…" else "Offloading…" } else if (busy.isEmpty()) msg = "Reading the repository…"
        val mine = if (reading) seq else ++seq              // a change cancels the meaning of any read still in flight
        scope.launch(Dispatchers.IO) {
            var r = try {
                if (method == "GET") link.fetch(path) else link.http.postJson("${link.base}$path", JSONObject(), link.session)
            } catch (e: Exception) { null }
            val failed = r == null && !reading
            if (failed) r = try { link.fetch("/v1/plugins") } catch (e: Exception) { null }       // what is really running now
            withContext(Dispatchers.Main) {
                if (r != null && (!reading || mine == seq)) { v = r; Plugins.update(r); if (!failed && path.endsWith("/load") && (r.optJSONArray("running")?.let { a -> (0 until a.length()).any { i -> a.getJSONObject(i).optString("id") == id } } == true)) onLoaded(id) }
                if (!reading) { busy = ""; msg = if (failed) "The Mac didn't answer in time. This is what it shows now; try again." else "" }
                else if (busy.isEmpty() && !msg.startsWith("The Mac")) msg = ""
            }
        }
    }
    LaunchedEffect(conn) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        link.fetch("/v1/plugins")?.let { v = it; Plugins.update(it) }
        call("/v1/plugins/refresh", "POST", "")
    }
    val j = v
    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 24.dp), verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(top = 12.dp, bottom = 28.dp)) {
        if (j == null) { item { Note(if (conn == Conn.CONNECTED) "Looking…" else "Echo can't be reached right now.") }; return@LazyColumn }
        val running = j.optJSONArray("running").objs()
        item { Title("RUNNING NOW") }
        if (running.isEmpty()) item { Note("No plugins are running. Echo is lean: just his own core.") }
        items(running) { p ->
            Panel {
                Text(p.optString("name") + "  v" + p.optString("version"), color = Gold, fontSize = 18.sp)
                Text(p.optString("description"), color = MCream, fontSize = 16.sp, modifier = Modifier.padding(top = 4.dp))
                p.optJSONArray("does").let { d -> if (d != null) for (i in 0 until d.length()) Text("• " + d.optString(i), color = MMuted, fontSize = 14.sp, modifier = Modifier.padding(top = 4.dp)) }
                Row(Modifier.padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    OutlinedButton({ call("/v1/plugins/${p.optString("id")}/offload", "POST", p.optString("id")) }, enabled = busy.isEmpty(), shape = RoundedCornerShape(12.dp)) { Text("Offload", color = MCream, fontSize = 16.sp) }
                    OutlinedButton({ flip(p.optString("id")) }, shape = RoundedCornerShape(12.dp)) { Text("Info", color = Gold, fontSize = 16.sp) }
                }
                if (p.optString("id") in open) PluginInfo(p)
            }
        }
        item { Title("AVAILABLE FROM NEWTRICKS") }
        val avail = j.optJSONArray("available").objs()
        if (avail.isEmpty()) item { Note(j.optString("error").ifBlank { "The repository has no plugins yet." }) }
        items(avail) { p ->
            val id = p.optString("id"); val loaded = p.optBoolean("loaded"); val update = p.optBoolean("update")
            Panel {
                Text(p.optString("name") + "  v" + p.optString("version") + if (update) " · update available" else "", color = if (loaded) Gold else MCream, fontSize = 18.sp)
                Text(p.optString("description"), color = MMuted, fontSize = 15.sp, modifier = Modifier.padding(top = 4.dp))
                Row(Modifier.padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (loaded && update) Button({ call("/v1/plugins/$id/load", "POST", id) }, enabled = busy.isEmpty(), shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = Gold, contentColor = Ink)) { Text("Update", fontSize = 16.sp) }
                    if (loaded) OutlinedButton({ call("/v1/plugins/$id/offload", "POST", id) }, enabled = busy.isEmpty(), shape = RoundedCornerShape(12.dp)) { Text("Offload", color = MCream, fontSize = 16.sp) }
                    else Button({ call("/v1/plugins/$id/load", "POST", id) }, enabled = busy.isEmpty(), shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = Gold, contentColor = Ink)) { Text("Load", fontSize = 16.sp) }
                    OutlinedButton({ flip(id) }, shape = RoundedCornerShape(12.dp)) { Text("Info", color = Gold, fontSize = 16.sp) }
                }
                if (id in open) PluginInfo(p)
            }
        }
        if (msg.isNotBlank()) item { Note(msg) }
        else if (j.optString("error").isNotBlank() && avail.isNotEmpty()) item { Note(j.optString("error")) }
    }
}


@Composable
private fun PluginInfo(p: JSONObject) {
    val info = p.optJSONObject("info")
    Column(Modifier.padding(top = 10.dp)) {
        Text(info?.optString("about").orEmpty().ifBlank { p.optString("description") }, color = MCream, fontSize = 15.sp)
        val feats = info?.optJSONArray("features")
        if (feats != null && feats.length() > 0) {
            Text("WHAT IT CAN DO", color = Gold, fontSize = 12.sp, letterSpacing = 1.5.sp, modifier = Modifier.padding(top = 10.dp, bottom = 2.dp))
            for (i in 0 until feats.length()) Text("• " + feats.optString(i), color = MMuted, fontSize = 14.sp, modifier = Modifier.padding(top = 2.dp))
        }
        val rules = p.optJSONArray("rules")
        if (rules != null && rules.length() > 0) {
            Text("HOW ECHO BEHAVES WITH IT", color = Gold, fontSize = 12.sp, letterSpacing = 1.5.sp, modifier = Modifier.padding(top = 10.dp, bottom = 2.dp))
            for (i in 0 until rules.length()) Text("• " + rules.optString(i), color = MMuted, fontSize = 14.sp, modifier = Modifier.padding(top = 2.dp))
        }
    }
}


/** Echo's friendly greetings (echolink/greet.py): each person's OWN on/off switch, shown on the System page (the loved one asked, 2026-11-18). Hidden until the Mac answers. */
@Composable
fun GreetingsCard(link: EchoLink?, conn: Conn) {
    var on by remember { mutableStateOf<Boolean?>(null) }
    var msg by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()
    LaunchedEffect(conn) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        link.fetch("/v1/greetings")?.let { if (it.optBoolean("available", false)) on = it.optBoolean("on", true) }
    }
    if (on == null) return
    Panel {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("Echo's greetings", color = MCream, fontSize = 20.sp)
                Text("When Echo sees you at the house, he may send you a friendly hello, sometimes with a picture of flowers. You can also just tell him \"stop the greetings\" or \"turn the greetings back on\".",
                    color = MMuted, fontSize = 15.sp, modifier = Modifier.padding(top = 4.dp))
            }
            Switch(checked = on == true, onCheckedChange = { v ->
                val before = on
                on = v
                scope.launch {
                    val ok = withContext(Dispatchers.IO) {
                        try { link?.let { it.http.postJson("${it.base}/v1/greetings", JSONObject().put("on", v), it.session) }; link != null } catch (e: Exception) { false }
                    }
                    if (ok) msg = if (v) "Greetings are on." else "Greetings are off." else { on = before; msg = "Couldn't reach Echo. Try again." }
                }
            })
        }
        if (msg.isNotBlank()) Note(msg)
    }
}
