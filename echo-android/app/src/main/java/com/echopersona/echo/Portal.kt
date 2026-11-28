package com.echopersona.echo

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.BitmapFactory
import android.print.PrintManager
import android.webkit.WebView
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

// the loved one's MSD Teacher Portal (Mac side: echolink/portal.py). A two-pane layout for a 10-inch tablet: tools on the left, the work on the right.
// Every tool shows only if the Mac lists its feature for THIS device, and the Mac also refuses a call for a tool that is off, so
// removing a tool from the loved one's tablet (and not the owner's) is a Mac setting, never a code change. Student data stays on the Mac;
// only student codes go toward any model; every document is a draft that the loved one checks and approves.

private val PCream = Color(0xFFEEE6D6)
private val PMuted = Color(0xFFA89F8F)
private val PCard = Color(0xFF1A1611)
private val PLine = Color(0xFF3A3020)
private val PWarn = Color(0xFFE0B060)

// ---- talking to the Mac ----
class Reply(val code: Int, val text: String) {
    val ok get() = code in 200..299
    fun obj(): JSONObject = try { JSONObject(text) } catch (_: Exception) { JSONObject() }
    fun arr(): JSONArray = try { JSONArray(text) } catch (_: Exception) { JSONArray() }
}

suspend fun EchoLink.call(method: String, path: String, body: JSONObject? = null): Reply = withContext(Dispatchers.IO) {
    try {
        val b = Request.Builder().url("$base/v1/portal/$path").header("Authorization", "Bearer $session")
        when (method) {
            "GET" -> b.get()
            "DELETE" -> b.delete()
            else -> b.method(method, (body ?: JSONObject()).toString().toRequestBody("application/json".toMediaType()))
        }
        http.newCall(b.build()).execute().use { Reply(it.code, it.body?.string() ?: "") }
    } catch (_: Exception) { Reply(0, "") }
}

private suspend fun EchoLink.sendItem(meta: JSONObject, file: ByteArray?, filename: String): Reply = withContext(Dispatchers.IO) {
    try {
        val mb = MultipartBody.Builder().setType(MultipartBody.FORM).addFormDataPart("meta", meta.toString())
        if (file != null) mb.addFormDataPart("file", filename, file.toRequestBody("application/octet-stream".toMediaType()))
        val r = Request.Builder().url("$base/v1/portal/items").header("Authorization", "Bearer $session").post(mb.build()).build()
        http.newCall(r).execute().use { Reply(it.code, it.body?.string() ?: "") }
    } catch (_: Exception) { Reply(0, "") }
}

fun JSONArray.objs(): List<JSONObject> = (0 until length()).map { getJSONObject(it) }
fun JSONObject.str(k: String) = optString(k, "").let { if (it == "null") "" else it }

// ---- small pieces ----
@Composable fun PHead(t: String) = Text(t, color = Gold, fontSize = 13.sp, letterSpacing = 2.sp, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
@Composable fun PNote(t: String, warn: Boolean = false) = Text(t, color = if (warn) PWarn else PMuted, fontSize = 15.sp, modifier = Modifier.padding(vertical = 6.dp))
@Composable fun PBox(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) = Column(
    modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(PCard).border(1.dp, PLine, RoundedCornerShape(14.dp)).padding(14.dp), content = content)

@Composable
fun Chips(options: List<Pair<String, String>>, selected: String, onPick: (String) -> Unit) = Row(
    Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
    options.forEach { (k, label) ->
        val on = k == selected
        Text(label, color = if (on) Ink else PCream, fontSize = 15.sp, modifier = Modifier.clip(RoundedCornerShape(20.dp))
            .background(if (on) Gold else PCard).border(1.dp, PLine, RoundedCornerShape(20.dp)).clickable { onPick(k) }.padding(horizontal = 14.dp, vertical = 8.dp))
    }
}

@Composable fun Field(v: String, label: String, modifier: Modifier = Modifier, lines: Int = 1, onChange: (String) -> Unit) =
    OutlinedTextField(v, onChange, label = { Text(label) }, minLines = lines, modifier = modifier.fillMaxWidth().padding(vertical = 4.dp))

@Composable
fun Action(t: String, enabled: Boolean = true, strong: Boolean = true, onClick: () -> Unit) =
    if (strong) Button(onClick, enabled = enabled, shape = RoundedCornerShape(12.dp), colors = ButtonDefaults.buttonColors(containerColor = Gold, contentColor = Ink),
        modifier = Modifier.padding(top = 6.dp, end = 8.dp)) { Text(t, fontSize = 16.sp) }
    else OutlinedButton(onClick, enabled = enabled, shape = RoundedCornerShape(12.dp), modifier = Modifier.padding(top = 6.dp, end = 8.dp)) { Text(t, color = PCream, fontSize = 16.sp) }

// ---- the portal ----
private val SECTIONS = listOf("glance" to "At a glance", "inbox" to "Inbox", "portal_students" to "Students", "portal_collect" to "Collect", "portal_journal" to "Journal",
    "portal_documents" to "Documents", "portal_iep_help" to "IEP help", "portal_conference" to "Conference",
    "portal_schedules" to "Schedules", "portal_progress" to "Progress")

@Composable
fun PortalScreen(link: EchoLink?, conn: Conn, features: List<String>?, recorder: Recorder) {
    val mine = SECTIONS.filter { features == null || (if (it.first == "glance" || it.first == "inbox") "portal_documents" else it.first) in features }
    var section by remember { mutableStateOf("") }
    var student by remember { mutableStateOf("") }
    var students by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var loaded by remember { mutableStateOf(false) }
    var reload by remember { mutableStateOf(0) }
    LaunchedEffect(conn, reload, features) {
        if (link == null || conn != Conn.CONNECTED) return@LaunchedEffect
        val r = link.call("GET", "students")
        if (r.ok) { students = r.arr().objs(); loaded = true; if (student.isBlank() || students.none { it.str("code") == student }) student = students.firstOrNull()?.str("code") ?: "" }
    }
    if (section.isBlank() || mine.none { it.first == section }) section = mine.firstOrNull()?.first ?: ""
    val canStudents = features == null || "portal_students" in features
    Row(Modifier.fillMaxSize()) {
        Column(Modifier.width(230.dp).fillMaxHeight().background(PCard).verticalScroll(rememberScrollState()).padding(14.dp)) {
            Text("MSD Teacher Portal", color = Gold, fontSize = 15.sp, modifier = Modifier.padding(bottom = 10.dp))
            mine.forEach { (k, label) ->
                Text(label, color = if (k == section) Ink else PCream, fontSize = 18.sp, modifier = Modifier.fillMaxWidth().padding(vertical = 3.dp).clip(RoundedCornerShape(10.dp))
                    .background(if (k == section) Gold else Color.Transparent).clickable { section = k }.padding(horizontal = 12.dp, vertical = 12.dp))
            }
            if (mine.isEmpty()) PNote("Nothing is switched on for this tablet.")
        }
        Column(Modifier.weight(1f).fillMaxHeight().padding(horizontal = 22.dp, vertical = 12.dp)) {
            if (students.isNotEmpty() && section !in listOf("portal_students", "glance", "inbox"))
                Chips(students.map { it.str("code") to (it.str("name").split(" ").firstOrNull().orEmpty().ifBlank { it.str("code") } + " · " + it.str("code")) }, student) { student = it }
            if (conn != Conn.CONNECTED && !loaded) PNote("Echo can't be reached right now.", warn = true)
            when (section) {
                "glance" -> GlancePane(link, conn, features)
                "inbox" -> InboxPane(link, conn)
                "portal_students" -> StudentsPane(link, students, canStudents) { reload++ }
                "portal_collect" -> CollectPane(link, student, recorder)
                "portal_journal" -> JournalPane(link, student)
                "portal_documents" -> DocumentsPane(link, student, features, null, "Document center")
                "portal_iep_help" -> DocumentsPane(link, student, features, setOf("iep", "plaafp", "goals"), "IEP help")
                "portal_conference" -> DocumentsPane(link, student, features, setOf("conference"), "Conference summaries")
                "portal_schedules" -> DocumentsPane(link, student, features, setOf("visual_schedule", "adult_schedule"), "Schedules")
                "portal_progress" -> ProgressPane(link, student)
                else -> {}
            }
        }
    }
}

@Composable
private fun StudentsPane(link: EchoLink?, students: List<JSONObject>, enabled: Boolean, changed: () -> Unit) {
    val scope = rememberCoroutineScope()
    var name by remember { mutableStateOf("") }
    var grade by remember { mutableStateOf("") }
    var confirm by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf("") }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { PHead("STUDENTS") }
        item { PNote("Each student gets a code (like Student A). Only the code ever leaves this Mac toward a writing helper, never the name.") }
        items(students) { s ->
            PBox {
                Text(s.str("name"), color = PCream, fontSize = 20.sp)
                Text("${s.str("code")}${s.str("grade").let { if (it.isBlank()) "" else " · grade $it" }}", color = PMuted, fontSize = 15.sp)
                if (confirm == s.str("code")) Row {
                    Action("Yes, remove", strong = true) { scope.launch { link?.call("DELETE", "students/${s.str("code")}"); confirm = ""; changed() } }
                    Action("Keep", strong = false) { confirm = "" }
                } else Action("Remove", strong = false) { confirm = s.str("code") }
            }
        }
        item {
            PBox {
                Text("Add a student", color = Gold, fontSize = 15.sp)
                Field(name, "Name (stays on the Mac)") { name = it }
                Field(grade, "Grade (optional)") { grade = it }
                Action("Add", enabled = name.isNotBlank()) {
                    scope.launch {
                        val r = link?.call("POST", "students", JSONObject().put("name", name.trim()).put("grade", grade.trim()))
                        if (r?.ok == true) { name = ""; grade = ""; msg = ""; changed() } else msg = "That didn't save. Try again."
                    }
                }
                if (msg.isNotBlank()) PNote(msg, warn = true)
            }
        }
    }
}

@Composable
private fun CollectPane(link: EchoLink?, student: String, recorder: Recorder) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var kind by remember { mutableStateOf("note") }
    var text by remember { mutableStateOf("") }
    var cat by remember { mutableStateOf("present_levels") }
    var label by remember { mutableStateOf("") }
    var value by remember { mutableStateOf("") }
    var unit by remember { mutableStateOf("") }
    var quality by remember { mutableStateOf("3") }
    var signif by remember { mutableStateOf("3") }
    var msg by remember { mutableStateOf("") }
    var recording by remember { mutableStateOf(false) }
    var recent by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var refresh by remember { mutableStateOf(0) }
    LaunchedEffect(student, refresh) { if (link != null && student.isNotBlank()) recent = link.call("GET", "collected?student=" + java.net.URLEncoder.encode(student, "UTF-8")).arr().objs().takeLast(8).reversed() }
    fun meta(k: String) = JSONObject().put("id", "it" + UUID.randomUUID().toString().replace("-", "").take(20)).put("student", student).put("kind", k)
        .put("created", java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.US).format(java.util.Date())).put("quality", quality.toInt()).put("significance", signif.toInt())
    fun done(r: Reply?) { if (r?.ok == true) { msg = "Saved."; text = ""; value = ""; label = ""; refresh++ } else msg = "That didn't save (${r?.code ?: 0}). Nothing was lost: try again." }
    val pickPhoto = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri == null || student.isBlank()) return@rememberLauncherForActivityResult
        scope.launch {
            val bytes = withContext(Dispatchers.IO) { ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } }
            val mime = ctx.contentResolver.getType(uri) ?: "image/jpeg"
            val ext = when { "png" in mime -> ".png"; "heic" in mime -> ".heic"; else -> ".jpg" }
            if (bytes != null) done(link?.sendItem(meta("photo").put("text", text).put("category", cat), bytes, "photo$ext"))
        }
    }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { PHead("COLLECT") }
        if (student.isBlank()) { item { PNote("Pick or add a student first.") }; return@LazyColumn }
        item { Chips(listOf("note" to "Note", "measure" to "Measurement", "audio" to "Voice note", "photo" to "Photo"), kind) { kind = it; msg = "" } }
        item {
            PBox {
                when (kind) {
                    "note" -> { Field(text, "What you saw or did", lines = 3) { text = it }
                        Chips(listOf("present_levels" to "Present levels", "assessment" to "Assessment", "baseline" to "Baseline", "progress" to "Progress", "behavior" to "Behavior", "other" to "Other"), cat) { cat = it } }
                    "measure" -> { Field(label, "What was measured (for example: words said)") { label = it }
                        Row { Field(value, "Number", Modifier.weight(1f)) { value = it }; Spacer(Modifier.width(10.dp)); Field(unit, "Unit", Modifier.weight(1f)) { unit = it } } }
                    "audio" -> PNote("Press and talk. It is written down on the Mac, and the recording is kept.")
                    "photo" -> { PNote("Choose a photo of the student's work. It is read on the Mac."); Field(text, "Caption (optional)") { text = it } }
                }
                Spacer(Modifier.height(8.dp))
                Text("How reliable is this? (1 rough guess … 5 measured carefully)", color = PMuted, fontSize = 14.sp)
                Chips((1..5).map { "$it" to "$it" }, quality) { quality = it }
                Text("How important for the IEP? (1 minor … 5 central)", color = PMuted, fontSize = 14.sp, modifier = Modifier.padding(top = 8.dp))
                Chips((1..5).map { "$it" to "$it" }, signif) { signif = it }
                Row(Modifier.padding(top = 6.dp)) {
                    when (kind) {
                        "note" -> Action("Save note", enabled = text.isNotBlank()) { scope.launch { done(link?.sendItem(meta("note").put("text", text).put("category", cat), null, "")) } }
                        "measure" -> Action("Save measurement", enabled = label.isNotBlank() && value.toDoubleOrNull() != null) {
                            scope.launch { done(link?.sendItem(meta("measure").put("label", label).put("value", value).put("unit", unit).put("category", "progress"), null, "")) } }
                        "audio" -> Action(if (recording) "Stop and save" else "Record", strong = !recording) {
                            if (!recording) { recording = true; recorder.record(quietLimitMs = 60_000, noSpeechMs = 60_000) { wav -> recording = false
                                if (wav != null) scope.launch { done(link?.sendItem(meta("audio").put("category", cat), wav, "note.wav")) } else msg = "Nothing was recorded." } }
                            else recorder.finish() }
                        "photo" -> Action("Choose a photo") { pickPhoto.launch("image/*") }
                    }
                }
                if (msg.isNotBlank()) PNote(msg, warn = !msg.startsWith("Saved"))
            }
        }
        item { PHead("RECENT FOR THIS STUDENT") }
        if (recent.isEmpty()) item { PNote("Nothing collected yet.") }
        items(recent) { it2 -> PBox { Text(it2.str("text").ifBlank { it2.str("label").ifBlank { "(${it2.str("kind")})" } }, color = PCream, fontSize = 16.sp)
            Text(it2.str("kind") + "  ·  " + it2.str("created").ifBlank { it2.str("received") }, color = PMuted, fontSize = 13.sp) } }
    }
}

@Composable
private fun JournalPane(link: EchoLink?, student: String) {
    var notes by remember { mutableStateOf<List<JSONObject>?>(null) }
    LaunchedEffect(student) { if (link != null) notes = link.call("GET", "journal" + if (student.isBlank()) "" else "?student=" + java.net.URLEncoder.encode(student, "UTF-8")).obj().optJSONArray("notes")?.objs() }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { PHead("AUDIO NOTES JOURNAL") }
        if (notes == null) item { PNote("Looking…") } else if (notes!!.isEmpty()) item { PNote("No notes yet for this student.") }
        items(notes ?: emptyList()) { n ->
            PBox {
                Text(n.str("text").ifBlank { if (n.str("status") == "ready") "(no words)" else "Being written down on the Mac…" }, color = PCream, fontSize = 17.sp)
                Text(n.str("when") + "  ·  " + n.str("kind") + (n.str("category").takeIf { it.isNotBlank() }?.let { "  ·  $it" } ?: ""), color = PMuted, fontSize = 13.sp)
            }
        }
    }
}

@Composable
private fun ProgressPane(link: EchoLink?, student: String) {
    var series by remember { mutableStateOf<List<JSONObject>?>(null) }
    LaunchedEffect(student) { if (link != null && student.isNotBlank()) series = link.call("GET", "progress/" + java.net.URLEncoder.encode(student, "UTF-8")).obj().optJSONArray("series")?.objs() }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { PHead("PROGRESS MONITORING") }
        if (series == null) item { PNote("Looking…") } else if (series!!.isEmpty()) item { PNote("No measurements yet. Save a Measurement under Collect and it shows here.") }
        items(series ?: emptyList()) { s ->
            val pts = (s.optJSONArray("points")?.objs() ?: emptyList()).map { it.optDouble("value") }
            PBox {
                Text(s.str("label"), color = PCream, fontSize = 18.sp)
                Text("${pts.size} measurements · latest ${pts.lastOrNull()?.let { if (it % 1.0 == 0.0) it.toInt().toString() else "%.1f".format(it) } ?: "—"} ${s.str("unit")}", color = PMuted, fontSize = 14.sp)
                if (pts.size >= 2) {
                    val lo = pts.min(); val hi = pts.max()
                    androidx.compose.foundation.Canvas(Modifier.fillMaxWidth().height(90.dp).padding(top = 8.dp)) {
                        val span = (hi - lo).takeIf { it > 0 } ?: 1.0
                        fun at(i: Int) = Offset(size.width * i / (pts.size - 1), (size.height * (1 - (pts[i] - lo) / span)).toFloat().coerceIn(4f, size.height - 4f))
                        for (i in 0 until pts.size - 1) drawLine(Gold, at(i), at(i + 1), strokeWidth = 5f)
                        for (i in pts.indices) drawCircle(Gold, 7f, at(i))
                    }
                }
            }
        }
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun DocView(link: EchoLink?, id: String, title: String, kind: String, canPrint: Boolean, canPictures: Boolean, close: () -> Unit, deleted: () -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var html by remember(id) { mutableStateOf<String?>(null) }
    var web by remember { mutableStateOf<WebView?>(null) }
    var confirm by remember { mutableStateOf(false) }
    var editPictures by remember { mutableStateOf(false) }
    var stamp by remember { mutableStateOf(0) }
    LaunchedEffect(id, stamp) { html = link?.let { l -> l.call("GET", "docs/$id/view").let { if (it.ok) it.text else "<p>This document can't be opened right now.</p>" } } }
    if (editPictures) { PicturesEditor(link, id) { editPictures = false; stamp++ }; return }
    Column(Modifier.fillMaxSize()) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Action("Back", strong = false, onClick = close)
            if (kind == "visual_schedule" && canPictures) Action("Pictures") { editPictures = true }
            if (canPrint) Action("Print") {
                scope.launch {   // printing is the one place real names may be shown: on this tablet's own print job
                    val named = link?.call("GET", "docs/$id/view?names=true")
                    val h = if (named?.ok == true) named.text else html ?: return@launch
                    val w = WebView(ctx).apply { settings.javaScriptEnabled = false }
                    w.webViewClient = object : android.webkit.WebViewClient() {
                        override fun onPageFinished(v: WebView, url: String?) {
                            (ctx.getSystemService(Context.PRINT_SERVICE) as PrintManager).print(title.ifBlank { "Document" }, v.createPrintDocumentAdapter(title.ifBlank { "Document" }), android.print.PrintAttributes.Builder().build())
                        }
                    }
                    w.loadDataWithBaseURL(null, h, "text/html", "utf-8", null)
                }
            }
            if (!confirm) Action("Delete", strong = false) { confirm = true } else Action("Yes, delete") { scope.launch { link?.call("DELETE", "docs/$id"); deleted() } }
        }
        PNote("This is a draft written from what you collected. Check it and edit it before it goes anywhere. Nothing leaves this Mac without you.")
        AndroidView({ c -> WebView(c).apply { settings.javaScriptEnabled = false; setBackgroundColor(android.graphics.Color.WHITE); web = this } },
            Modifier.fillMaxSize().clip(RoundedCornerShape(12.dp)), update = { w -> html?.let { w.loadDataWithBaseURL(null, it, "text/html", "utf-8", null) } })
    }
}

@Composable
private fun DocumentsPane(link: EchoLink?, student: String, features: List<String>?, only: Set<String>?, title: String) {
    val scope = rememberCoroutineScope()
    var kinds by remember { mutableStateOf<JSONObject?>(null) }
    var docs by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var open by remember { mutableStateOf<JSONObject?>(null) }
    var kind by remember { mutableStateOf("") }
    var inputs by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var fromDoc by remember { mutableStateOf("") }
    var preview by remember { mutableStateOf<JSONObject?>(null) }
    var msg by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var refresh by remember { mutableStateOf(0) }
    LaunchedEffect(refresh, features) {
        if (link == null) return@LaunchedEffect
        kinds = link.call("GET", "kinds").obj()
        docs = link.call("GET", "docs").arr().objs().filter { only == null || it.str("kind") in only }
    }
    val kk = kinds?.optJSONObject("kinds")
    val keys = (kk?.keys()?.asSequence()?.toList() ?: emptyList()).filter { only == null || it in only }
    if (kind.isBlank() || kind !in keys) kind = keys.firstOrNull() ?: ""
    val labels = kinds?.optJSONObject("input_labels")
    val needs = kk?.optJSONObject(kind)?.optJSONArray("inputs")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
    if (open != null) {
        DocView(link, open!!.str("id"), open!!.str("title"), open!!.str("kind"), features?.contains("portal_print") != false,
            features?.contains("portal_schedules") != false, { open = null }) { open = null; refresh++ }
        return
    }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { PHead(title.uppercase()) }
        if (keys.isEmpty()) { item { PNote(if (kinds == null) "Looking…" else "Nothing is switched on here for this tablet.") } }
        else {
            item { Chips(keys.map { it to (kk?.optJSONObject(it)?.optString("label") ?: it) }, kind) { kind = it; preview = null; msg = "" } }
            item {
                PBox {
                    Text("New draft for ${student.ifBlank { "…choose a student above" }}", color = Gold, fontSize = 15.sp)
                    if (needs.contains("from_iep")) {
                        PNote("Which IEP is this about?")
                        val ieps = docs.filter { it.str("kind") == "iep" && it.str("code") == student }
                        if (ieps.isEmpty()) PNote("No IEP for this student yet. Write one under IEP help first.", warn = true)
                        else Chips(ieps.map { it.str("id") to it.str("title").ifBlank { it.str("created") } }, fromDoc) { fromDoc = it }
                    }
                    needs.filter { it != "from_iep" }.forEach { n -> Field(inputs[n] ?: "", labels?.optString(n) ?: n, lines = if (n == "notes") 2 else 3) { v -> inputs = inputs + (n to v) } }
                    Row {
                        Action("Fill from what I collected", strong = false, enabled = student.isNotBlank()) {
                            scope.launch { val r = link?.call("GET", "collected/inputs?student=" + java.net.URLEncoder.encode(student, "UTF-8")); r?.obj()?.let { o -> inputs = inputs + o.keys().asSequence().associateWith { o.str(it) } } }
                        }
                        Action("Show what will be sent", strong = false, enabled = student.isNotBlank()) {
                            scope.launch { preview = link?.call("POST", "preview", JSONObject().put("inputs", JSONObject(inputs.filterKeys { it in needs }))).takeIf { it?.ok == true }?.obj() }
                        }
                        Action(if (busy) "Writing…" else "Write draft", enabled = student.isNotBlank() && !busy && (!needs.contains("from_iep") || fromDoc.isNotBlank())) {
                            busy = true; msg = ""
                            scope.launch {
                                val body = JSONObject().put("kind", kind).put("code", student).put("inputs", JSONObject(inputs.filterKeys { it in needs })).apply { if (needs.contains("from_iep")) put("from_doc", fromDoc) }
                                val j = link?.call("POST", "write", body)
                                val jid = j?.obj()?.optString("job").orEmpty()
                                var state = JSONObject()
                                var tries = 0
                                while (jid.isNotBlank() && tries++ < 240) { state = link?.call("GET", "job/$jid")?.obj() ?: JSONObject(); if (state.optString("state") != "writing") break; delay(2000) }
                                busy = false
                                if (state.optString("state") == "done") { refresh++; msg = "Draft ready: open it below, check it and edit it." }
                                else msg = "The draft didn't finish (${state.optString("error", state.optString("state"))}). Nothing was saved. Try again."
                            }
                        }
                    }
                    if (preview != null) {
                        PNote("This is exactly what a writing helper would see (names replaced by codes):")
                        val sc = preview!!.optJSONObject("scrubbed")
                        sc?.keys()?.forEach { k -> Text("${labels?.optString(k) ?: k}: ${sc.optString(k)}", color = PCream, fontSize = 14.sp, modifier = Modifier.padding(vertical = 2.dp)) }
                        val maybe = preview!!.optJSONArray("maybe_names")
                        if (maybe != null && maybe.length() > 0) PNote("These words still look like names: " + (0 until maybe.length()).joinToString(", ") { maybe.optString(it) } + ". Change them before writing.", warn = true)
                    }
                    if (msg.isNotBlank()) PNote(msg, warn = !msg.startsWith("Draft ready"))
                }
            }
        }
        item { PHead("YOUR DOCUMENTS") }
        val mineDocs = docs.filter { student.isBlank() || it.str("code") == student }
        if (mineDocs.isEmpty()) item { PNote("No documents yet for this student.") }
        items(mineDocs) { d ->
            PBox(Modifier.clickable { open = d }) {
                Text(d.str("title").ifBlank { d.str("label") }, color = PCream, fontSize = 18.sp)
                Text("${d.str("label")} · ${d.str("code")} · ${d.str("created")}" + (if (d.str("written_by").isNotBlank()) " · draft by ${d.str("written_by")}" else ""), color = PMuted, fontSize = 13.sp)
            }
        }
    }
}

// ---- picking the pictures for a visual schedule ----
private val picCache = mutableMapOf<String, ImageBitmap>()
private val publicHttp = OkHttpClient()      // only for the public symbol libraries' thumbnails; student data never goes through it

private suspend fun EchoLink.picture(path: String, key: String): ImageBitmap? = picCache[key] ?: withContext(Dispatchers.IO) {
    try {
        http.newCall(Request.Builder().url("$base/v1/portal/$path").header("Authorization", "Bearer $session").build()).execute().use { r ->
            if (!r.isSuccessful) null else r.body!!.bytes().let { b -> BitmapFactory.decodeByteArray(b, 0, b.size, BitmapFactory.Options().apply { inSampleSize = 2 })?.asImageBitmap() }
        }
    } catch (_: Exception) { null }
}?.also { picCache[key] = it }

private suspend fun symbolThumb(url: String): ImageBitmap? = picCache["sym:$url"] ?: withContext(Dispatchers.IO) {
    try {
        publicHttp.newCall(Request.Builder().url(url).build()).execute().use { r ->
            if (!r.isSuccessful) null else r.body!!.bytes().let { b -> BitmapFactory.decodeByteArray(b, 0, b.size, BitmapFactory.Options().apply { inSampleSize = 2 })?.asImageBitmap() }
        }
    } catch (_: Exception) { null }
}?.also { picCache["sym:$url"] = it }

@Composable
private fun Thumb(load: suspend () -> ImageBitmap?, key: Any, size: Int, onClick: (() -> Unit)? = null, label: String = "") {
    var img by remember(key) { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(key) { img = load() }
    Column(Modifier.width(size.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Box(Modifier.size(size.dp).clip(RoundedCornerShape(10.dp)).background(Color.White).border(1.dp, PLine, RoundedCornerShape(10.dp))
            .then(if (onClick != null) Modifier.clickable { onClick() } else Modifier), contentAlignment = Alignment.Center) {
            val i = img
            if (i != null) Image(i, label, Modifier.fillMaxSize().padding(4.dp), contentScale = ContentScale.Fit)
        }
        if (label.isNotBlank()) Text(label, color = PMuted, fontSize = 11.sp, maxLines = 1, modifier = Modifier.padding(top = 2.dp))
    }
}

@Composable
private fun PicturesEditor(link: EchoLink?, id: String, done: () -> Unit) {
    val scope = rememberCoroutineScope()
    var rows by remember { mutableStateOf<List<JSONObject>?>(null) }
    var stamps by remember { mutableStateOf<Map<Int, Int>>(emptyMap()) }
    var pick by remember { mutableStateOf(-1) }
    var choices by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var mine by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var q by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    LaunchedEffect(id) { rows = link?.call("GET", "docs/$id/pictures")?.arr()?.objs() }
    fun changed(r: Reply?, row: Int) {
        busy = false
        if (r?.ok == true) { rows = r.arr().objs(); stamps = stamps + (row to (stamps[row] ?: 0) + 1); msg = ""; pick = -1 }
        else msg = "That didn't work${if (r?.code == 502) " (the picture library couldn't be reached: check the internet)" else ""}. Try again."
    }
    fun search(row: Int, word: String) {
        scope.launch {
            val r = link?.call("GET", "docs/$id/pictures/$row/choices?q=" + java.net.URLEncoder.encode(word, "UTF-8"))
            if (r?.ok == true) { choices = r.obj().optJSONArray("symbols")?.objs() ?: emptyList(); msg = if (choices.isEmpty()) "No pictures found for that word. Try another word." else "" }
            else msg = "Couldn't search for pictures right now."
        }
    }
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 28.dp)) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Action("Done", strong = false, onClick = done)
                Action(if (busy) "Working…" else "Add pictures automatically", enabled = !busy) {
                    busy = true; scope.launch { changed(link?.call("POST", "docs/$id/pictures/auto"), -1); (rows ?: emptyList()).forEach { r -> stamps = stamps + (r.optInt("row") to ((stamps[r.optInt("row")] ?: 0) + 1)) } }
                }
            }
            PNote("Each row can have a clear picture. Tap Change to search symbols or use one of your own photos. Pictures are remembered for the same word next time.")
            if (msg.isNotBlank()) PNote(msg, warn = true)
        }
        if (rows == null) item { PNote("Looking…") }
        items(rows ?: emptyList()) { r ->
            val row = r.optInt("row")
            PBox {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (r.optBoolean("has_picture")) Thumb({ link?.picture("docs/$id/pictures/$row", "$id:$row:${stamps[row] ?: 0}") }, "$id:$row:${stamps[row] ?: 0}", 96)
                    else Box(Modifier.size(96.dp).clip(RoundedCornerShape(10.dp)).border(1.dp, PLine, RoundedCornerShape(10.dp)), contentAlignment = Alignment.Center) { Text("no picture", color = PMuted, fontSize = 12.sp) }
                    Column(Modifier.padding(start = 14.dp).weight(1f)) {
                        Text(r.str("activity").ifBlank { r.str("idea") }, color = PCream, fontSize = 19.sp)
                        if (r.str("idea").isNotBlank() && r.str("idea") != r.str("activity")) Text("picture idea: ${r.str("idea")}", color = PMuted, fontSize = 13.sp)
                        Row {
                            Action(if (r.optBoolean("has_picture")) "Change" else "Add picture", strong = false) {
                                pick = if (pick == row) -1 else row; q = r.str("idea").ifBlank { r.str("activity") }; choices = emptyList()
                                if (pick == row) { search(row, q); scope.launch { mine = link?.call("GET", "phone-photos")?.arr()?.objs() ?: emptyList() } }
                            }
                            if (r.optBoolean("has_picture")) Action("Remove", strong = false) { scope.launch { changed(link?.call("DELETE", "docs/$id/pictures/$row"), row) } }
                        }
                    }
                }
                if (pick == row) {
                    Spacer(Modifier.height(8.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Field(q, "Search another word", Modifier.weight(1f)) { q = it }
                        Action("Search", enabled = q.isNotBlank()) { search(row, q) }
                    }
                    if (choices.isNotEmpty()) {
                        LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            items(choices) { c ->
                                Thumb({ symbolThumb(c.str("url")) }, c.str("url"), 104, { busy = true; scope.launch { changed(link?.call("POST", "docs/$id/pictures/$row/symbol", JSONObject().put("id", c.str("id"))), row) } }, c.str("label"))
                            }
                        }
                        PNote("Symbols from ARASAAC and Global Symbols. The source is credited on the printed page.")
                    }
                    if (mine.isNotEmpty()) {
                        PHead("OR USE ONE OF YOUR PHOTOS")
                        LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            items(mine) { m ->
                                Thumb({ link?.picture("phone-photo/${m.str("id")}", "photo:${m.str("id")}") }, "photo:${m.str("id")}", 104,
                                    { busy = true; scope.launch { changed(link?.call("POST", "docs/$id/pictures/$row/phone", JSONObject().put("item", m.str("id"))), row) } }, m.str("label"))
                            }
                        }
                    }
                }
            }
        }
    }
}
