package com.echopersona.echo

import android.print.PrintAttributes
import android.print.PrintManager
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

// the loved one's filing screens (Mac side: echolink/filing.py). The Mac holds the real copy of every scan and its student/category;
// this device only shows it, so a wiped tablet gets everything back just by asking again. Echo only SUGGESTS: nothing is filed
// until the loved one taps Yes / picks a folder.

private val Ok = Color(0xFF8BC48A)
private val FCream = Color(0xFFEEE6D6)
private val FMuted = Color(0xFFA89F8F)
private val FCard = Color(0xFF1A1611)
private val FLine = Color(0xFF3A3020)
private val FWarn = Color(0xFFE0B060)
private fun short(label: String) = label.substringBefore(" (").substringBefore(" / ")

private class Cats(val labels: Map<String, String>, val custom: List<String>) {
    fun label(k: String) = labels[k] ?: k
}

private suspend fun loadCats(link: EchoLink?): Cats {
    val r = link?.call("GET", "filing/categories")?.takeIf { it.ok }?.obj() ?: return Cats(emptyMap(), emptyList())
    val labels = r.optJSONArray("categories")?.objs()?.associate { it.str("key") to it.str("label") } ?: emptyMap()
    val custom = r.optJSONArray("custom")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
    return Cats(labels, custom)
}

/** Download a Mac PDF and open Android's print sheet (which also has "Save as PDF" = export). */
private suspend fun printDoc(ctx: android.content.Context, link: EchoLink, docId: String, name: String): Boolean {
    val f = withContext(Dispatchers.IO) {
        try {
            File(ctx.cacheDir, "print-$docId.pdf").also { out -> link.http.newCall(Request.Builder().url("${link.base}/v1/docs/$docId/pdf")
                .header("Authorization", "Bearer ${link.session}").build()).execute().use { if (!it.isSuccessful) throw Exception(); out.writeBytes(it.body!!.bytes()) } }
        } catch (_: Exception) { null }
    } ?: return false
    ctx.getSystemService(PrintManager::class.java).print(name, PdfPrint(f, name), PrintAttributes.Builder().build())
    return true
}

// ---------------------------------------------------------------- at a glance
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun GlancePane(link: EchoLink?, conn: Conn, features: List<String>?) {
    var glance by remember { mutableStateOf<JSONObject?>(null) }
    var cats by remember { mutableStateOf(Cats(emptyMap(), emptyList())) }
    var open by remember { mutableStateOf("") }
    var tick by remember { mutableStateOf(0) }
    LaunchedEffect(conn, tick) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        link.call("GET", "filing/glance").takeIf { it.ok }?.let { glance = it.obj() }
        cats = loadCats(link)
    }
    val g = glance
    val students = g?.optJSONArray("students")?.objs() ?: emptyList()
    students.firstOrNull { it.str("code") == open }?.let { s ->
        FolderPane(link, conn, s, g?.optJSONArray("required")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList(), cats) { open = ""; tick++ }
        return
    }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { PHead("AT A GLANCE") }
        if (g == null) { item { PNote(if (conn == Conn.CONNECTED) "Looking…" else "Echo can't be reached right now.", warn = conn != Conn.CONNECTED) }; return@LazyColumn }
        val missing = students.sumOf { it.optJSONArray("missing")?.length() ?: 0 }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Tile("${g.optInt("inbox")}", "pages waiting in your Inbox", Modifier.weight(1f))
                Tile("$missing", "required pages still missing", Modifier.weight(1f))
                Tile("${students.size}", "students", Modifier.weight(1f))
            }
        }
        if (students.isEmpty()) item { PNote("No students yet. Add them under Students.") }
        items(students.chunked(2)) { pair ->
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                pair.forEach { s -> StudentCard(s, cats, Modifier.weight(1f)) { open = s.str("code") } }
                if (pair.size == 1) Spacer(Modifier.weight(1f))
            }
        }
    }
}

@Composable private fun Tile(big: String, small: String, modifier: Modifier) = PBox(modifier) {
    Text(big, color = Gold, fontSize = 30.sp); Text(small, color = FMuted, fontSize = 14.sp)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun StudentCard(s: JSONObject, cats: Cats, modifier: Modifier, onClick: () -> Unit) {
    val have = s.optJSONArray("have")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
    val missing = s.optJSONArray("missing")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
    val pct = s.optInt("percent")
    Column(modifier.clip(RoundedCornerShape(14.dp)).background(FCard).border(1.dp, FLine, RoundedCornerShape(14.dp)).clickable { onClick() }.padding(14.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(54.dp), contentAlignment = Alignment.Center) {
                Canvas(Modifier.fillMaxSize()) {
                    val w = 7.dp.toPx(); val inset = w / 2
                    drawArc(FLine, 0f, 360f, false, Offset(inset, inset), Size(size.width - w, size.height - w), style = Stroke(w))
                    drawArc(Ok, -90f, 360f * pct / 100f, false, Offset(inset, inset), Size(size.width - w, size.height - w), style = Stroke(w, cap = StrokeCap.Round))
                }
                Text("$pct%", color = FCream, fontSize = 14.sp)
            }
            Column(Modifier.padding(start = 12.dp)) {
                Text(s.str("name").ifBlank { s.str("code") }, color = FCream, fontSize = 19.sp)
                Text("${s.str("code")} · ${s.optInt("pages")} pages", color = FMuted, fontSize = 14.sp)
            }
        }
        FlowRow(Modifier.padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            have.forEach { Tag("✓ " + short(cats.label(it)), Ok) }
            missing.forEach { Tag(short(cats.label(it)), FWarn) }
        }
    }
}

@Composable private fun Tag(t: String, c: Color) = Text(t, color = c, fontSize = 12.sp,
    modifier = Modifier.clip(RoundedCornerShape(12.dp)).background(c.copy(alpha = 0.16f)).padding(horizontal = 9.dp, vertical = 3.dp))

// ---------------------------------------------------------------- one student's folder
@Composable
private fun FolderPane(link: EchoLink?, conn: Conn, s: JSONObject, required: List<String>, cats: Cats, back: () -> Unit) {
    val code = s.str("code")
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var folders by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableStateOf(0) }
    var note by remember { mutableStateOf("") }
    LaunchedEffect(conn, tick) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        link.call("GET", "filing/student/$code").takeIf { it.ok }?.let { folders = it.obj().optJSONObject("folders") }
    }
    val f = folders
    val shown = (required + (f?.keys()?.asSequence()?.toList() ?: emptyList())).distinct()
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { TextButton(back) { Text("‹ At a glance", color = Gold, fontSize = 17.sp) } }
        item { Text(s.str("name").ifBlank { code }, color = FCream, fontSize = 26.sp); PNote("$code · everything below is kept on the Mac.") }
        if (note.isNotBlank()) item { PNote(note, warn = true) }
        items(shown) { key ->
            val docs = f?.optJSONArray(key)?.objs() ?: emptyList()
            PBox {
                Text(if (key in required || cats.labels.containsKey(key)) cats.label(key) else "$key (your folder)", color = Gold, fontSize = 15.sp)
                if (docs.isEmpty()) Text("Nothing filed yet", color = FWarn, fontSize = 14.sp, modifier = Modifier.padding(top = 6.dp))
                docs.forEach { d ->
                    Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(d.str("name"), color = FCream, fontSize = 17.sp)
                            Text("${d.str("created")} · ${d.optInt("pages")} page${if (d.optInt("pages") == 1) "" else "s"}", color = FMuted, fontSize = 13.sp)
                        }
                        Action("PDF / Print", strong = false) { scope.launch { if (link == null || !printDoc(ctx, link, d.str("id"), d.str("name"))) note = "Couldn't get that page from Echo right now." } }
                        Action("Unfile", strong = false) { scope.launch { link?.call("POST", "filing/unfile/${d.str("id")}"); tick++ } }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------- inbox
@Composable
fun InboxPane(link: EchoLink?, conn: Conn) {
    var rows by remember { mutableStateOf<List<JSONObject>?>(null) }
    var review by remember { mutableStateOf("") }
    var tick by remember { mutableStateOf(0) }
    LaunchedEffect(conn, tick) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        link.call("GET", "filing/inbox").takeIf { it.ok }?.let { rows = it.obj().optJSONArray("inbox")?.objs() }
    }
    if (review.isNotBlank()) { Column(Modifier.verticalScroll(rememberScrollState())) {
        TextButton({ review = ""; tick++ }) { Text("‹ Inbox", color = Gold, fontSize = 17.sp) }
        FileCard(link, review, null) { review = ""; tick++ } }; return }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { PHead("INBOX") }
        item { PNote("Pages saved by the Scanner wait here. Echo suggests where each belongs; nothing is filed until you say so.") }
        val r = rows
        if (r == null) item { PNote(if (conn == Conn.CONNECTED) "Looking…" else "Echo can't be reached right now.", warn = conn != Conn.CONNECTED) }
        else if (r.isEmpty()) item { PNote("All caught up.") }
        else items(r) { d ->
            PBox {
                Text(d.str("name"), color = FCream, fontSize = 18.sp)
                Text("${d.str("created")} · ${d.optInt("pages")} pages · ${if (d.str("status") == "ready") "Echo has read it" else "Echo is reading it…"}", color = FMuted, fontSize = 14.sp)
                Action("Review", enabled = d.str("status") == "ready") { review = d.str("id") }
            }
        }
    }
}

// ---------------------------------------------------------------- the confirm card (used by the Inbox and the I.E.P. button)
@Composable
fun FileCard(link: EchoLink?, docId: String, rescan: (() -> Unit)?, done: () -> Unit) {
    val scope = rememberCoroutineScope()
    var sug by remember(docId) { mutableStateOf<JSONObject?>(null) }
    var cats by remember { mutableStateOf(Cats(emptyMap(), emptyList())) }
    var people by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tries by remember(docId) { mutableStateOf(0) }
    var manual by remember(docId) { mutableStateOf(false) }
    var stu by remember(docId) { mutableStateOf("") }
    var cat by remember(docId) { mutableStateOf("") }
    var msg by remember(docId) { mutableStateOf("") }
    var filed by remember(docId) { mutableStateOf("") }
    LaunchedEffect(docId) {
        cats = loadCats(link)
        link?.call("GET", "filing/glance")?.takeIf { it.ok }?.let { people = it.obj().optJSONArray("students")?.objs() ?: emptyList() }
        repeat(60) {
            val r = link?.call("GET", "filing/suggest/$docId")
            if (r?.ok == true && r.obj().str("step") != "reading") { sug = r.obj(); return@LaunchedEffect }
            delay(2000)
        }
        msg = "Echo is taking a long time to read it. It will wait in your Inbox."
    }
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (filed.isNotBlank()) {
            Text("✓ Filed", color = Ok, fontSize = 24.sp); PNote(filed)
            Action("OK", onClick = done); return@Column
        }
        val s = sug
        if (s == null) { PNote(msg.ifBlank { "Echo is reading the page…" }, warn = msg.isNotBlank()); if (msg.isNotBlank()) Action("OK", strong = false, onClick = done); return@Column }
        val alts = s.optJSONArray("alternatives")?.objs() ?: emptyList()
        val guess = if (tries == 0) s.optJSONObject("category") else alts.getOrNull(tries)
        val found = s.optJSONObject("student")
        val who = stu.ifBlank { found?.str("id") ?: "" }
        val whoName = people.firstOrNull { it.str("code") == who }?.str("name")?.ifBlank { who } ?: found?.str("name") ?: who
        fun file(category: String, student: String) = scope.launch {
            val r = link?.call("POST", "filing/file/$docId", JSONObject().put("student", student).put("category", category))
            if (r?.ok == true) filed = "Filed under ${cats.labels[category] ?: category} in ${people.firstOrNull { it.str("code") == student }?.str("name") ?: student}'s folder. The Mac keeps the copy."
            else msg = "That didn't save. Try again."
        }
        if (manual) {
            Text("File manually", color = FCream, fontSize = 22.sp)
            Text("Student", color = Gold, fontSize = 14.sp)
            StudentPick(people, who) { stu = it }
            Text("Folder", color = Gold, fontSize = 14.sp, modifier = Modifier.padding(top = 8.dp))
            Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).border(1.dp, FLine, RoundedCornerShape(12.dp))) {
                (cats.labels.entries.map { it.key to it.value } + cats.custom.map { it to "$it  (your folder)" }).forEach { (k, l) ->
                    Text(l, color = if (k == cat) Ink else FCream, fontSize = 16.sp, modifier = Modifier.fillMaxWidth().background(if (k == cat) Gold else Color.Transparent)
                        .clickable { cat = k }.padding(horizontal = 14.dp, vertical = 11.dp))
                }
            }
            var newFolder by remember { mutableStateOf("") }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Field(newFolder, "New folder of your own", Modifier.weight(1f)) { newFolder = it }
                Action("Add", enabled = newFolder.isNotBlank(), strong = false) { scope.launch { link?.call("POST", "filing/custom", JSONObject().put("name", newFolder.trim())); cats = loadCats(link); cat = newFolder.trim(); newFolder = "" } }
            }
            if (msg.isNotBlank()) PNote(msg, warn = true)
            Row { Action("File it", enabled = who.isNotBlank() && cat.isNotBlank()) { file(cat, who) }; Action("Back", strong = false) { manual = false } }
            return@Column
        }
        // the question Echo asks
        val q = when {
            guess != null && who.isNotBlank() -> "Is this a ${guess.str("label")} for $whoName?"
            who.isNotBlank() -> "I can tell this is for $whoName, but not what kind of page it is."
            guess != null -> "This looks like ${guess.str("label")}, but I can't find the student. Who is it for?"
            else -> "I couldn't tell the student or the kind of page."
        }
        Text(q, color = FCream, fontSize = 22.sp)
        if (guess != null && tries > 0) PNote("This is my next best guess.")
        if (who.isBlank()) { Text("Student", color = Gold, fontSize = 14.sp); StudentPick(people, who) { stu = it } }
        if (msg.isNotBlank()) PNote(msg, warn = true)
        Row {
            if (guess != null) Action("Yes, file it", enabled = who.isNotBlank()) { file(guess.str("key"), who) }
            Action("Try again", strong = false) {
                if (tries + 1 < alts.size) tries++ else if (rescan != null) rescan() else { manual = true; msg = "" }
            }
            Action("File manually", strong = guess == null) { manual = true; msg = ""; cat = guess?.str("key") ?: "" }
        }
    }
}

@Composable
private fun StudentPick(people: List<JSONObject>, selected: String, pick: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        OutlinedButton({ open = true }, shape = RoundedCornerShape(12.dp)) {
            Text(people.firstOrNull { it.str("code") == selected }?.let { it.str("name").ifBlank { it.str("code") } } ?: "Choose the student ▾", color = FCream, fontSize = 17.sp)
        }
        DropdownMenu(open, { open = false }) {
            people.forEach { p -> DropdownMenuItem({ Text(p.str("name").ifBlank { p.str("code") } + "  ·  " + p.str("code")) }, { pick(p.str("code")); open = false }) }
        }
    }
}

// ---------------------------------------------------------------- the I.E.P. button on Show Echo: scan -> send -> Echo suggests -> the loved one approves
@Composable
fun IepScanFlow(link: EchoLink?, conn: Conn, store: ScanStore, uploader: Uploader, scan: Triple<java.io.InputStream, java.io.InputStream?, Int>, rescan: () -> Unit, done: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val localId = remember(scan) { store.add(scan.first, scan.second, "Scan " + SimpleDateFormat("MMM d, h:mm a", Locale.US).format(Date()), "Inbox", emptyList()).id }
    var docId by remember(scan) { mutableStateOf<String?>(null) }
    val prog by uploader.progress.collectAsState()
    LaunchedEffect(scan, conn) {
        uploader.kick()
        while (docId == null) {
            docId = store.all().firstOrNull { it.id == localId }?.docId
            if (docId == null) delay(700)
        }
    }
    Column(Modifier.fillMaxSize().background(Color(0xFF100D09)).verticalScroll(rememberScrollState()).padding(28.dp).widthIn(max = 760.dp)) {
        Text("I.E.P. scan", color = Gold, fontSize = 14.sp, letterSpacing = 2.sp)
        val d = docId
        if (d == null) {
            PNote(prog[localId] ?: if (conn == Conn.CONNECTED) "Sending to Echo…" else "Saved here. It goes to your Inbox as soon as Echo can be reached.")
            Action("Close", strong = false, onClick = done)
        } else FileCard(link, d, {
            scope.launch { withContext(Dispatchers.IO) { try { link?.http?.newCall(Request.Builder().url("${link.base}/v1/docs/$d").header("Authorization", "Bearer ${link.session}").delete().build())?.execute()?.close() } catch (_: Exception) {} }
                store.forgetDoc(d); rescan() }
        }, done)
    }
}
