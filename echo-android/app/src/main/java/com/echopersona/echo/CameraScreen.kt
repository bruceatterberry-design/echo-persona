package com.echopersona.echo

import android.content.ContentValues
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.provider.MediaStore
import android.util.LruCache
import android.widget.Toast
import android.view.WindowManager
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import android.os.SystemClock
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch as launchIn
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.conflate
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

// The carport camera, native: a live picture that streams as fast as the camera makes it, buttons for the saved views, press-and-hold arrows that
// turn the camera while a finger is down, and a full-screen view (pinch to zoom, drag to look around). The same full-screen viewer shows Cat Roll and
// alert pictures with Keep and Delete at the bottom right. Everything goes through Echo Link to the Mac (echolink/app.py /v1/camera/*); the camera's
// login never reaches the tablet. The Mac checks every request again (core/watchcontrol.py).

private val CamCream = Color(0xFFEEE6D6)
private val CamMuted = Color(0xFFA89F8F)
private val CamCard = Color(0xFF1A1611)
private val CamLine = Color(0xFF3A3020)
private val CamBad = Color(0xFFE08A70)

// ------------------------------------------------------------------------------------------------------------ which camera

/** Which camera the Camera screen and the full-screen view look at: "" = the front camera, otherwise the name the Mac gave it ("patio"). Shared, so both screens always agree. */
internal object CamSel { var cam by mutableStateOf("") }

private const val PLAYOUT_MS = 250L

private fun camQ(cam: String) = if (cam.isBlank()) "" else "?cam=" + java.net.URLEncoder.encode(cam, "UTF-8")

// ------------------------------------------------------------------------------------------------------------ talking to the Mac

private suspend fun cameraState(link: EchoLink): JSONObject? = withContext(Dispatchers.IO) {
    try { link.http.getJson("${link.base}/v1/camera/state" + camQ(CamSel.cam), link.session) } catch (_: Exception) { null }
}

/** "Clear alerts": hides the alerts now showing for the camera being looked at (the Mac remembers per person; new alerts still arrive). Nothing is deleted. */
private suspend fun clearAlertsOnMac(link: EchoLink): Boolean = withContext(Dispatchers.IO) {
    try { link.http.postJson("${link.base}/v1/camera/alerts/clear" + camQ(CamSel.cam), JSONObject(), link.session); true } catch (_: Exception) { false }
}

private suspend fun cameraAlerts(link: EchoLink): List<JSONObject> = withContext(Dispatchers.IO) {
    try {
        val a = link.http.getJson("${link.base}/v1/camera/alerts" + camQ(CamSel.cam), link.session).optJSONArray("items") ?: JSONArray()
        (0 until a.length()).map { a.getJSONObject(it) }
    } catch (_: Exception) { emptyList() }
}

/** One camera request ({"do": ...}). Returns the Mac's answer ({"ok": bool, "say"/"why": text}) or null if it couldn't be reached. */
private suspend fun cameraControl(link: EchoLink, body: JSONObject): JSONObject? = withContext(Dispatchers.IO) {
    try { if (CamSel.cam.isNotBlank()) body.put("cam", CamSel.cam); link.http.postJson("${link.base}/v1/camera/control", body, link.session) } catch (_: Exception) { null }
}

/** A full-quality still (the Mac grabs it at 1080p and keeps a copy). Returns the JPEG bytes, or null. */
private suspend fun cameraSnapshot(link: EchoLink): ByteArray? = withContext(Dispatchers.IO) {
    try {
        val client = link.http.newBuilder().readTimeout(25, TimeUnit.SECONDS).build()
        val req = Request.Builder().url("${link.base}/v1/camera/snapshot" + camQ(CamSel.cam)).header("Authorization", "Bearer ${link.session}").post("{}".toRequestBody(JSON_TYPE)).build()
        client.newCall(req).execute().use { r -> if (r.isSuccessful) r.body!!.bytes() else null }
    } catch (_: Exception) { null }
}

/** Into the tablet's Photos (Pictures/Echo). Needs no permission on Android 10+. */
private fun saveToPhotos(ctx: Context, bytes: ByteArray): Boolean = try {
    val name = "Echo-camera-" + java.text.SimpleDateFormat("yyyyMMdd-HHmmss", java.util.Locale.US).format(java.util.Date()) + ".jpg"
    val values = ContentValues().apply {
        put(MediaStore.Images.Media.DISPLAY_NAME, name); put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg"); put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Echo")
    }
    val uri = ctx.contentResolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
    if (uri == null) false else { ctx.contentResolver.openOutputStream(uri)?.use { it.write(bytes) }; true }
} catch (_: Exception) { false }

/**
 * The live picture, as it arrives. The Mac sends one continuous stream of JPEGs (multipart/x-mixed-replace) so there is no request per picture;
 * [conflate] means a slow screen always shows the NEWEST picture and never falls behind. Reconnects by itself.
 */
private fun liveFrames(link: EchoLink, cam: String): Flow<ImageBitmap> = flow {
    val client = link.http.newBuilder().readTimeout(20, TimeUnit.SECONDS).build()      // a dead stream is noticed after 20 s of silence
    while (true) {
        try {
            val req = Request.Builder().url("${link.base}/v1/camera/live" + camQ(cam)).header("Authorization", "Bearer ${link.session}").build()
            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
                val src = resp.body!!.source()
                while (true) {
                    var len = -1
                    while (true) {                                           // part headers, up to the blank line
                        val line = src.readUtf8LineStrict()
                        if (line.isEmpty()) { if (len >= 0) break else continue }
                        if (line.startsWith("Content-Length:", ignoreCase = true)) len = line.substringAfter(':').trim().toInt()
                    }
                    val bytes = src.readByteArray(len.toLong())
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.let { emit(it.asImageBitmap()) }
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            delay(1500)
        }
    }
}.flowOn(Dispatchers.IO).conflate()

@Composable
private fun rememberLiveFrame(link: EchoLink?, active: Boolean, cam: String): State<ImageBitmap?> {
    val frame = remember { mutableStateOf<ImageBitmap?>(null) }
    val owner = LocalLifecycleOwner.current
    LaunchedEffect(link, active, cam) {
        frame.value = null                                                     // another camera: don't show the old camera's last picture
        if (link == null || !active) return@LaunchedEffect
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {          // the stream stops when the app is in the background
            // A short play-out buffer: frames are held about a quarter of a second and shown in step, so bursts and gaps on the network
            // (Wi-Fi, the relay through Echo Link) don't show up as jerky motion. The newest frame that is due is always the one shown.
            val queue = ArrayDeque<Pair<Long, ImageBitmap>>()
            coroutineScope {
                launchIn { while (isActive) {
                    val now = SystemClock.elapsedRealtime()
                    var due: ImageBitmap? = null
                    while (queue.isNotEmpty() && now - queue.first().first >= PLAYOUT_MS) due = queue.removeFirst().second
                    if (due != null) frame.value = due
                    delay(16)
                } }
                liveFrames(link, cam).collect { queue.addLast(SystemClock.elapsedRealtime() to it); while (queue.size > 12) queue.removeFirst() }
            }
        }
    }
    return frame
}

// ------------------------------------------------------------------------------------------------------------ pictures from the Mac

private object PictureCache {
    val cache = object : LruCache<String, Bitmap>(48 * 1024 * 1024) { override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
}

private suspend fun loadPicture(link: EchoLink, path: String): ImageBitmap? = withContext(Dispatchers.IO) {
    PictureCache.cache.get(path)?.let { return@withContext it.asImageBitmap() }
    try {
        link.http.newCall(Request.Builder().url(link.base + path).header("Authorization", "Bearer ${link.session}").build()).execute().use { r ->
            if (!r.isSuccessful) return@withContext null
            val b = r.body!!.bytes()
            BitmapFactory.decodeByteArray(b, 0, b.size)?.also { PictureCache.cache.put(path, it) }?.asImageBitmap()
        }
    } catch (_: Exception) { null }
}

@Composable
private fun NetImage(link: EchoLink?, path: String, modifier: Modifier = Modifier, scale: ContentScale = ContentScale.Fit) {
    var img by remember(path) { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(link, path) { if (link != null) img = loadPicture(link, path) }
    Box(modifier.background(Color(0xFF14110D)), contentAlignment = Alignment.Center) {
        img?.let { Image(it, null, Modifier.fillMaxSize(), contentScale = scale) } ?: Text("…", color = CamMuted, fontSize = 18.sp)
    }
}

// ------------------------------------------------------------------------------------------------------------ the Camera screen

/** What the Camera screen and the full-screen live view share: what the Mac says about the camera, the buttons' actions, and press-and-hold turning. */
private class CameraKit(val link: EchoLink?, val scope: CoroutineScope, val ctx: Context) {
    var state by mutableStateOf<JSONObject?>(null)
    var msg by mutableStateOf("")
    var minutes by mutableStateOf(15)
    private var job: Job? = null
    suspend fun refresh() { link?.let { cameraState(it) }?.let { state = it } }
    fun send(body: JSONObject) {
        val l = link ?: return
        scope.launch {
            val r = cameraControl(l, body.put("minutes", minutes))
            msg = if (r == null) "Echo can't be reached right now." else if (r.optBoolean("ok")) r.optString("say") else r.optString("why").ifBlank { "That didn't go through." }
            refresh()
        }
    }
    fun snapshot() {
        val l = link ?: return
        scope.launch {
            msg = "Taking a picture…"
            val bytes = cameraSnapshot(l)
            msg = if (bytes == null) "Couldn't take the picture." else if (saveToPhotos(ctx, bytes)) "Saved to Photos (a copy is on the Mac too)." else "Got the picture but couldn't save it here."
            if (bytes != null) Toast.makeText(ctx, "Snapshot saved to Photos", Toast.LENGTH_SHORT).show()
        }
    }
    fun light(on: Boolean) = send(JSONObject().put("do", "light").put("on", on))
    fun sos(on: Boolean) = send(JSONObject().put("do", if (on) "sos" else "sos_stop"))
    val sosOn: Boolean get() = state?.optJSONObject("status")?.optJSONObject("sos")?.optBoolean("on") == true
    val lightOn: Boolean get() = state?.optJSONObject("status")?.optJSONObject("light")?.optBoolean("on") == true
    val turning = Turning(
        start = { dx, dy ->
            job?.cancel()
            job = scope.launch {
                while (isActive) {
                    link?.let { cameraControl(it, JSONObject().put("do", "move").put("dx", dx).put("dy", dy).put("minutes", minutes)) }
                    delay(600)
                }
            }
        },
        stop = {
            job?.cancel(); job = null
            scope.launch { link?.let { cameraControl(it, JSONObject().put("do", "stop").put("minutes", minutes)) } }
        })
}

@Composable
private fun rememberCameraKit(link: EchoLink?, connected: Boolean): CameraKit {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    val kit = remember(link) { CameraKit(link, scope, ctx) }
    LaunchedEffect(link, connected) { if (connected) while (true) { kit.refresh(); delay(3000) } }
    DisposableEffect(kit) { onDispose { kit.turning.stop() } }
    return kit
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun CameraScreen(link: EchoLink?, conn: Conn) {
    val connected = link != null && conn == Conn.CONNECTED
    var alerts by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var full by remember { mutableStateOf(false) }
    var pictures by remember { mutableStateOf<PicturesRequest?>(null) }
    val kit = rememberCameraKit(link, connected)
    val scope = rememberCoroutineScope()
    val frame by rememberLiveFrame(link, connected && !full, CamSel.cam)            // while the full-screen view is open it reads the stream itself
    LaunchedEffect(link, conn, CamSel.cam) { alerts = emptyList(); if (connected && link != null) while (true) { alerts = cameraAlerts(link); delay(20_000) } }

    val views = kit.state?.optJSONArray("views") ?: JSONArray()
    val status = kit.state?.optJSONObject("status")
    val hold = status?.optJSONObject("hold")
    val current = hold?.optString("view") ?: status?.optString("view").orEmpty()

    BoxWithConstraints(Modifier.fillMaxSize()) {
        val wide = maxWidth >= 760.dp
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            // which camera (only when Echo has more than one)
            val cams = kit.state?.optJSONArray("cameras")
            if (cams != null && cams.length() > 1) FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                for (i in 0 until cams.length()) {
                    val c = cams.getJSONObject(i)
                    Chip(c.optString("label"), CamSel.cam == c.optString("id")) { if (CamSel.cam != c.optString("id")) { CamSel.cam = c.optString("id"); kit.state = null; kit.msg = "" } }
                }
            }
            // where the camera is, and who is steering it
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(CamCard).border(1.dp, CamLine, RoundedCornerShape(14.dp)).padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                val where = viewName(current)
                Text(when {
                    !connected -> "Echo can't be reached right now."
                    hold != null -> "Held on $where until ${hold.optString("until").drop(11).take(5)}."
                    status != null && current.isNotBlank() -> "Following its normal schedule (now on $where${if (status.optBoolean("dark")) ", night mode" else ""})."
                    else -> "Waiting for the camera service…"
                }, color = CamCream, fontSize = 16.sp, modifier = Modifier.weight(1f))
                if (hold != null) Chip("Back to normal schedule", false) { kit.send(JSONObject().put("do", "release")) }
            }
            if (wide) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(14.dp), verticalAlignment = Alignment.Top) {
                LivePicture(frame, Modifier.weight(1.25f)) { full = true }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(12.dp)) { Controls(views, current, kit) }
            } else {
                LivePicture(frame, Modifier.fillMaxWidth()) { full = true }
                Controls(views, current, kit)
            }
            if (kit.msg.isNotBlank()) Text(kit.msg, color = CamMuted, fontSize = 15.sp)
            // underneath: the alerts
            Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                Text("ALERTS", color = Gold, fontSize = 13.sp, letterSpacing = 2.sp)
                if (alerts.isNotEmpty() && link != null) Chip("Clear alerts", false) {
                    scope.launch { if (clearAlertsOnMac(link)) alerts = emptyList() else kit.msg = "Couldn't clear the alerts." }
                }
            }
            if (alerts.isEmpty()) Card { Text("No alerts in the last three days. That's good news.", color = CamCream, fontSize = 16.sp) }
            alerts.forEach { a ->
                val imgs = a.optJSONArray("images")?.let { arr -> (0 until arr.length()).map { arr.getString(it) } } ?: emptyList()
                Card(Modifier.border(1.dp, if (a.optBoolean("loud")) Gold.copy(alpha = 0.6f) else CamLine, RoundedCornerShape(14.dp))) {
                    Text(a.optString("title"), color = CamCream, fontSize = 17.sp)
                    Text(a.optString("at").replace('T', ' ').take(16), color = CamMuted, fontSize = 14.sp)
                    if (a.optString("detail").isNotBlank()) Text(a.optString("detail"), color = CamCream, fontSize = 15.sp, modifier = Modifier.padding(top = 4.dp))
                    if (imgs.isNotEmpty()) Row(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        imgs.take(2).forEachIndexed { i, path ->
                            NetImage(link, path, Modifier.width(220.dp).aspectRatio(16f / 9f).clip(RoundedCornerShape(10.dp)).clickable {
                                pictures = PicturesRequest(imgs.map { Pic(it, a.optString("title"), a.optString("at").replace('T', ' ').take(16), "", false, false) }, i)
                            }, ContentScale.Crop)
                        }
                    }
                }
            }
            Spacer(Modifier.height(24.dp))
        }
    }
    if (full) LiveViewer(link) { full = false }
    pictures?.let { PicturesViewer(link, it) { pictures = null } }
}

/** The live picture over the whole tablet, with the controls floating on top. Opened from the Camera screen and from the Home plugin's live picture. */
@Composable
fun LiveViewer(link: EchoLink?, onClose: () -> Unit) {
    val kit = rememberCameraKit(link, link != null)
    var hardware by remember(CamSel.cam) { mutableStateOf(true) }          // the camera's own H.264 video on the tablet's hardware decoder; if it can't play, fall back to the picture stream
    val frame by rememberLiveFrame(link, link != null && !hardware, CamSel.cam)
    FullScreenDialog(onClose) { LiveFullScreen(frame, kit, onClose, link, hardware) { hardware = false } }
}

/**
 * The camera's live video, played by the tablet's HARDWARE H.264 decoder (ExoPlayer). The Mac passes the camera's video through without re-encoding
 * (echolink /v1/camera/h264), so motion is the camera's own 15 pictures a second, decoded by the chip made for it: smooth, light on the battery, no picture-by-picture relay.
 * Small buffers keep the delay short (about 1-2 s, mostly the wait for the first key frame). Pinch to zoom, double-tap to reset, tap for the controls.
 */
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
private fun HardwareVideo(link: EchoLink, cam: String, onTap: () -> Unit, onFailed: () -> Unit) {
    val ctx = LocalContext.current
    var playing by remember(cam) { mutableStateOf(false) }
    var scale by remember { mutableFloatStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    val player = remember(link, cam) {
        val client = link.http.newBuilder().readTimeout(20, TimeUnit.SECONDS).build()
        val source = androidx.media3.datasource.okhttp.OkHttpDataSource.Factory(client).setDefaultRequestProperties(mapOf("Authorization" to "Bearer ${link.session}"))
        val load = androidx.media3.exoplayer.DefaultLoadControl.Builder().setBufferDurationsMs(1000, 3000, 300, 600).build()
        androidx.media3.exoplayer.ExoPlayer.Builder(ctx).setLoadControl(load)
            .setMediaSourceFactory(androidx.media3.exoplayer.source.DefaultMediaSourceFactory(source)).build().apply {
                setMediaItem(androidx.media3.common.MediaItem.Builder().setUri("${link.base}/v1/camera/h264" + camQ(cam)).setMimeType(androidx.media3.common.MimeTypes.VIDEO_MP2T).build())
                playWhenReady = true
                addListener(object : androidx.media3.common.Player.Listener {
                    override fun onPlayerError(error: androidx.media3.common.PlaybackException) { onFailed() }
                    override fun onRenderedFirstFrame() { playing = true }
                })
                prepare()
            }
    }
    val owner = LocalLifecycleOwner.current
    DisposableEffect(player, owner) {
        val obs = androidx.lifecycle.LifecycleEventObserver { _, e ->
            if (e == Lifecycle.Event.ON_STOP) { player.stop() }                       // in the background: no video fetched
            if (e == Lifecycle.Event.ON_START) { player.prepare(); player.playWhenReady = true }   // coming back: start at the live edge
        }
        owner.lifecycle.addObserver(obs)
        onDispose { owner.lifecycle.removeObserver(obs); player.release() }
    }
    Box(Modifier.fillMaxSize().background(Color.Black)
        .pointerInput(Unit) { detectTransformGestures { _, pan, zoom, _ -> scale = (scale * zoom).coerceIn(1f, 5f); offset = if (scale <= 1f) Offset.Zero else offset + pan } }
        .pointerInput(Unit) { detectTapGestures(onTap = { onTap() }, onDoubleTap = { scale = 1f; offset = Offset.Zero }) }) {
        androidx.compose.ui.viewinterop.AndroidView(
            factory = { c -> (android.view.LayoutInflater.from(c).inflate(R.layout.live_player_texture, null) as androidx.media3.ui.PlayerView).also { it.player = player } },
            update = { it.player = player },
            modifier = Modifier.fillMaxSize().graphicsLayer(scaleX = scale, scaleY = scale, translationX = offset.x, translationY = offset.y))
        if (!playing) Text("Starting the live video…", color = Color.White, fontSize = 16.sp, modifier = Modifier.align(Alignment.Center))
    }
}

private fun viewName(id: String) = when (id) {
    "" -> "…"; "custom" -> "a position you chose"; else -> id.replaceFirstChar { it.uppercase() }
}

@Composable
private fun Card(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) =
    Column(modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(CamCard).border(1.dp, CamLine, RoundedCornerShape(14.dp)).padding(16.dp), content = content)

@Composable
private fun Chip(label: String, on: Boolean, onClick: () -> Unit) =
    Text(label, color = if (on) Ink else CamCream, fontSize = 16.sp,
        modifier = Modifier.heightIn(min = 48.dp).clip(RoundedCornerShape(24.dp)).background(if (on) Gold else Color(0xFF241E15))
            .border(1.dp, if (on) Gold else CamLine, RoundedCornerShape(24.dp)).clickable { onClick() }.padding(horizontal = 18.dp, vertical = 13.dp))

@Composable
private fun LivePicture(frame: ImageBitmap?, modifier: Modifier, onTap: () -> Unit) {
    Box(modifier.aspectRatio(16f / 9f).clip(RoundedCornerShape(14.dp)).background(Color(0xFF14110D)).border(1.dp, CamLine, RoundedCornerShape(14.dp)).clickable { onTap() },
        contentAlignment = Alignment.Center) {
        if (frame != null) Image(frame, "Live picture from the carport camera. Tap for full screen.", Modifier.fillMaxSize(), contentScale = ContentScale.Fit)
        else Text("Connecting to the camera…", color = CamMuted, fontSize = 17.sp)
        Text("LIVE · tap for full screen", color = CamCream, fontSize = 12.sp, letterSpacing = 1.sp,
            modifier = Modifier.align(Alignment.BottomStart).padding(10.dp).clip(RoundedCornerShape(8.dp)).background(Color(0x99000000)).padding(horizontal = 8.dp, vertical = 3.dp))
    }
}

// ------------------------------------------------------------------------------------------------------------ the controls

/** Press-and-hold turning: while a finger is down the app repeats "move" about every 0.6 s; lifting it sends "stop". The Mac also stops the camera
 *  by itself a moment after the last "move", so a lost connection can never leave it turning. (The kit above makes one.) */
private class Turning(val start: (Int, Int) -> Unit, val stop: () -> Unit)

/** "Are you sure?" before an SOS. It says exactly what happens, including that nobody is called. */
@Composable
private fun SosAsk(onYes: () -> Unit, onNo: () -> Unit) = AlertDialog(onDismissRequest = onNo,
    title = { Text("Start the SOS?") },
    text = { Text("The camera's white light will flash for about a minute and the owner will get a text.\n\nThe camera's siren can't be sounded from here, and no one is called. If you need help, call 911 yourself.") },
    confirmButton = { TextButton(onYes) { Text("Yes, start the SOS") } },
    dismissButton = { TextButton(onNo) { Text("Cancel") } })

@Composable
private fun SosCard(kit: CameraKit) {
    var ask by remember { mutableStateOf(false) }
    Card(Modifier.border(1.dp, if (kit.sosOn) CamBad else CamLine, RoundedCornerShape(14.dp))) {
        Text("SOS", color = CamBad, fontSize = 13.sp, letterSpacing = 2.sp)
        if (kit.sosOn) {
            Text("SOS is on: the camera's white light is flashing and the owner has been texted.", color = CamCream, fontSize = 16.sp, modifier = Modifier.padding(vertical = 8.dp))
            Text("Stop the SOS", color = Color.White, fontSize = 18.sp, modifier = Modifier.clip(RoundedCornerShape(26.dp)).background(CamBad.copy(alpha = 0.85f)).clickable { kit.sos(false) }.padding(horizontal = 24.dp, vertical = 14.dp))
        } else {
            Text("Flashes the camera's white light for about a minute and texts the owner. It can't sound the siren, and no one is called.", color = CamMuted, fontSize = 14.sp, modifier = Modifier.padding(vertical = 8.dp))
            Text("🚨  SOS", color = Color.White, fontSize = 20.sp, modifier = Modifier.clip(RoundedCornerShape(26.dp)).background(CamBad.copy(alpha = 0.85f)).clickable { ask = true }.padding(horizontal = 28.dp, vertical = 14.dp))
        }
    }
    if (ask) SosAsk({ ask = false; kit.sos(true) }, { ask = false })
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Controls(views: JSONArray, current: String, kit: CameraKit) {
    SosCard(kit)
    Card {
        Text("LOOK AT", color = Gold, fontSize = 13.sp, letterSpacing = 2.sp)
        FlowRow(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            (0 until views.length()).map { views.getJSONObject(it) }.forEach { v ->
                Chip(v.optString("label"), v.optString("id") == current) { kit.send(JSONObject().put("do", "goto").put("name", v.optString("id"))) }
            }
        }
    }
    Card {
        Text("TURN THE CAMERA", color = Gold, fontSize = 13.sp, letterSpacing = 2.sp)
        Box(Modifier.fillMaxWidth().padding(vertical = 8.dp), contentAlignment = Alignment.Center) { TurnPad(Modifier, 84.dp, kit.turning) }
        Text("Hold a button to keep turning. It stays where you stop it for:", color = CamMuted, fontSize = 14.sp)
        FlowRow(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            for ((m, l) in listOf(5 to "5 minutes", 15 to "15 minutes", 60 to "1 hour", 120 to "2 hours")) Chip(l, kit.minutes == m) { kit.minutes = m }
        }
    }
    Card {
        Text("CAMERA TOOLS", color = Gold, fontSize = 13.sp, letterSpacing = 2.sp)
        FlowRow(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Chip("📷  Take a snapshot", false) { kit.snapshot() }
            Chip(if (kit.lightOn) "💡  White light: on (tap to turn off)" else "💡  Turn the white light on", kit.lightOn) { kit.light(!kit.lightOn) }
        }
        Text("The white light switches itself off after 10 minutes.", color = CamMuted, fontSize = 13.sp, modifier = Modifier.padding(top = 6.dp))
    }
}

@Composable
private fun TurnPad(modifier: Modifier, size: Dp, turning: Turning) {
    Column(modifier, horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        PadButton("▲", "Turn up", size, 0, 1, turning)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            PadButton("◀", "Turn left", size, -1, 0, turning)
            Box(Modifier.size(size).clip(RoundedCornerShape(size / 2)).background(Color(0xFF1F1A12)))
            PadButton("▶", "Turn right", size, 1, 0, turning)
        }
        PadButton("▼", "Turn down", size, 0, -1, turning)
    }
}

@Composable
private fun PadButton(label: String, description: String, size: Dp, dx: Int, dy: Int, turning: Turning) {
    var down by remember { mutableStateOf(false) }
    Box(Modifier.size(size).clip(RoundedCornerShape(22.dp)).background(if (down) Gold.copy(alpha = 0.45f) else Color(0xFF241E15))
        .border(1.dp, if (down) Gold else CamLine, RoundedCornerShape(22.dp)).semantics { contentDescription = description }
        .pointerInput(dx, dy) {
            detectTapGestures(onPress = {
                down = true
                turning.start(dx, dy)
                try { tryAwaitRelease() } finally { down = false; turning.stop() }
            })
        }, contentAlignment = Alignment.Center) { Text(label, color = CamCream, fontSize = 30.sp) }
}

// ------------------------------------------------------------------------------------------------------------ full screen

/** A window that takes the whole tablet: no status bar, no navigation bar (swipe from the edge to bring them back), screen kept on while looking. */
@Composable
private fun FullScreenDialog(onClose: () -> Unit, content: @Composable BoxScope.() -> Unit) {
    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false, dismissOnClickOutside = false)) {
        val view = LocalView.current
        SideEffect {
            (view.parent as? DialogWindowProvider)?.window?.let { w ->
                w.setLayout(WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.MATCH_PARENT)
                WindowCompat.setDecorFitsSystemWindows(w, false)
                WindowInsetsControllerCompat(w, w.decorView).apply {
                    hide(WindowInsetsCompat.Type.systemBars())
                    systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                }
                w.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
        }
        Box(Modifier.fillMaxSize().background(Color.Black)) { content() }
    }
}

/** Pinch to zoom, drag to look around, double-tap to zoom in or reset. A one-finger drag at normal size is NOT taken, so a pager can still swipe. */
@Composable
private fun ZoomablePicture(img: ImageBitmap?, onZoomed: (Boolean) -> Unit, onTap: () -> Unit, label: String) {
    var scale by remember { mutableFloatStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    var box by remember { mutableStateOf(androidx.compose.ui.unit.IntSize.Zero) }
    fun clamp(o: Offset, s: Float): Offset {
        val mx = (box.width * (s - 1f)) / 2f; val my = (box.height * (s - 1f)) / 2f
        return Offset(o.x.coerceIn(-mx, mx), o.y.coerceIn(-my, my))
    }
    Box(Modifier.fillMaxSize().onSizeChanged { box = it }
        .pointerInput(Unit) {
            detectTapGestures(onTap = { onTap() }, onDoubleTap = {
                if (scale > 1.05f) { scale = 1f; offset = Offset.Zero } else scale = 2.5f
                onZoomed(scale > 1.05f)
            })
        }
        .pointerInput(Unit) {
            awaitEachGesture {
                awaitFirstDown(requireUnconsumed = false)
                do {
                    val ev = awaitPointerEvent()
                    if (ev.changes.size > 1 || scale > 1.01f) {
                        val z = ev.calculateZoom(); val p = ev.calculatePan()
                        scale = (scale * z).coerceIn(1f, 6f)
                        offset = if (scale > 1.01f) clamp(offset + p, scale) else Offset.Zero
                        onZoomed(scale > 1.01f)
                        ev.changes.forEach { it.consume() }
                    }
                } while (ev.changes.any { it.pressed })
            }
        }, contentAlignment = Alignment.Center) {
        if (img != null) Image(img, label, Modifier.fillMaxSize().graphicsLayer(scaleX = scale, scaleY = scale, translationX = offset.x, translationY = offset.y), contentScale = ContentScale.Fit)
        else Text("…", color = CamMuted, fontSize = 20.sp)
    }
}

@Composable
private fun OverlayButton(label: String, on: Boolean = false, bad: Boolean = false, onClick: () -> Unit) =
    Text(label, color = if (on) Ink else if (bad) CamBad else Color.White, fontSize = 18.sp,
        modifier = Modifier.heightIn(min = 52.dp).clip(RoundedCornerShape(26.dp)).background(if (on) Gold else Color(0x99000000))
            .border(1.dp, if (on) Gold else if (bad) CamBad else Color(0x66FFFFFF), RoundedCornerShape(26.dp)).clickable { onClick() }.padding(horizontal = 20.dp, vertical = 14.dp))

/** The live picture over the whole tablet, with the controls floating on top (tap the picture to hide or show them). */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun LiveFullScreen(frame: ImageBitmap?, kit: CameraKit, close: () -> Unit, link: EchoLink?, hardware: Boolean, onHardwareFailed: () -> Unit) {
    var chrome by remember { mutableStateOf(true) }
    var askSos by remember { mutableStateOf(false) }
    val views = kit.state?.optJSONArray("views") ?: JSONArray()
    val status = kit.state?.optJSONObject("status")
    val current = status?.optJSONObject("hold")?.optString("view") ?: status?.optString("view").orEmpty()
    Box(Modifier.fillMaxSize()) {
        if (hardware && link != null) HardwareVideo(link, CamSel.cam, { chrome = !chrome }, onHardwareFailed)
        else ZoomablePicture(frame, {}, { chrome = !chrome }, "Live picture from the carport camera")
        if (chrome) {
            Text("LIVE", color = Color.White, fontSize = 13.sp, letterSpacing = 2.sp, modifier = Modifier.align(Alignment.TopStart).padding(20.dp).clip(RoundedCornerShape(8.dp)).background(Color(0x99000000)).padding(horizontal = 10.dp, vertical = 4.dp))
            Row(Modifier.align(Alignment.TopEnd).padding(16.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OverlayButton(if (kit.sosOn) "🚨  Stop SOS" else "🚨  SOS", on = false, bad = true) { if (kit.sosOn) kit.sos(false) else askSos = true }
                OverlayButton("📷  Snapshot") { kit.snapshot() }
                OverlayButton(if (kit.lightOn) "💡  Light: on" else "💡  Light", on = kit.lightOn) { kit.light(!kit.lightOn) }
                OverlayButton("✕  Close") { close() }
            }
            if (askSos) SosAsk({ askSos = false; kit.sos(true) }, { askSos = false })
            if (kit.msg.isNotBlank()) Text(kit.msg, color = Color.White, fontSize = 15.sp, modifier = Modifier.align(Alignment.TopCenter).padding(top = 76.dp).clip(RoundedCornerShape(12.dp)).background(Color(0x99000000)).padding(horizontal = 14.dp, vertical = 8.dp))
            Box(Modifier.align(Alignment.BottomStart).padding(20.dp).clip(RoundedCornerShape(24.dp)).background(Color(0x66000000)).padding(10.dp)) { TurnPad(Modifier, 72.dp, kit.turning) }
            FlowRow(Modifier.align(Alignment.BottomEnd).padding(20.dp).widthIn(max = 420.dp), horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                (0 until views.length()).map { views.getJSONObject(it) }.forEach { v ->
                    OverlayButton(v.optString("label"), v.optString("id") == current) { kit.send(JSONObject().put("do", "goto").put("name", v.optString("id"))) }
                }
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------------------ pictures full screen (Cat Roll, alerts)

class Pic(val path: String, val title: String, val sub: String, val snap: String, val fav: Boolean, val canAct: Boolean)
class PicturesRequest(val pics: List<Pic>, val index: Int)

/** What the Home plugin's page hands over: {"items":[{"snap","who","when","where","fav","canAct"}], "index": n}. Pictures come from /v1/camera/image/<plain name>. */
fun parsePicturesRequest(json: String): PicturesRequest? = try {
    val o = JSONObject(json)
    val a = o.optJSONArray("items") ?: JSONArray()
    val pics = (0 until a.length()).map { a.getJSONObject(it) }.filter { Regex("[A-Za-z0-9._-]{1,120}\\.jpg").matches(it.optString("snap")) }.map {
        Pic("/v1/camera/image/" + it.optString("snap") + camQ(it.optString("cam")), it.optString("who"), listOf(it.optString("when"), it.optString("where")).filter { s -> s.isNotBlank() }.joinToString(" · "),
            it.optString("snap"), it.optBoolean("fav"), it.optBoolean("canAct"))
    }
    if (pics.isEmpty()) null else PicturesRequest(pics, o.optInt("index").coerceIn(0, pics.lastIndex))
} catch (_: Exception) { null }

private val JSON_TYPE = "application/json".toMediaType()

/** Keep = a favourite, saved in the Home plugin's own store (the same place its page keeps it). */
private suspend fun setFavourite(link: EchoLink, snap: String, on: Boolean): Boolean = withContext(Dispatchers.IO) {
    try {
        val all = link.http.getJson("${link.base}/v1/plugins/home/store", link.session)
        val prefs = all.optJSONObject("cat_prefs") ?: JSONObject()
        val set = LinkedHashSet<String>(); prefs.optJSONArray("fav")?.let { a -> for (i in 0 until a.length()) set.add(a.getString(i)) }
        if (on) set.add(snap) else set.remove(snap)
        val list = JSONArray(); set.toList().takeLast(300).forEach { list.put(it) }
        prefs.put("fav", list)
        val req = Request.Builder().url("${link.base}/v1/plugins/home/store/cat_prefs").header("Authorization", "Bearer ${link.session}")
            .put(JSONObject().put("value", prefs).toString().toRequestBody(JSON_TYPE)).build()
        link.http.newCall(req).execute().use { it.isSuccessful }
    } catch (_: Exception) { false }
}

/** Delete = really remove the picture on the Mac (Echo's core does it, after this question was asked here). */
private suspend fun deletePicture(link: EchoLink, snap: String, cam: String): Boolean = withContext(Dispatchers.IO) {
    try {
        val body = JSONObject().put("tool", "home").put("args", JSONObject().put("view", "camera_ctl").put("do", "delete").put("name", snap).put("cam", cam))
        val r = link.http.postJson("${link.base}/v1/plugins/home/call", body, link.session)
        JSONObject(r.optString("result", "{}")).optBoolean("ok")
    } catch (_: Exception) { false }
}

/** A picture over the whole tablet: swipe for the next, pinch to zoom, Keep and Delete at the bottom right. */
@Composable
fun PicturesViewer(link: EchoLink?, req: PicturesRequest, onClose: () -> Unit) {
    var pics by remember { mutableStateOf(req.pics) }
    val scope = rememberCoroutineScope()
    var ask by remember { mutableStateOf(false) }
    var note by remember { mutableStateOf("") }
    var zoomed by remember { mutableStateOf(false) }
    var chrome by remember { mutableStateOf(true) }
    FullScreenDialog(onClose) {
        if (pics.isEmpty()) { LaunchedEffect(Unit) { onClose() }; return@FullScreenDialog }
        val pager = rememberPagerState(initialPage = req.index.coerceIn(0, pics.lastIndex)) { pics.size }
        val page = pager.currentPage.coerceIn(0, pics.lastIndex)
        val pic = pics[page]
        HorizontalPager(pager, Modifier.fillMaxSize(), userScrollEnabled = !zoomed, key = { pics.getOrNull(it)?.path ?: it }) { i ->
            val p = pics.getOrNull(i)
            var img by remember(p?.path) { mutableStateOf<ImageBitmap?>(null) }
            LaunchedEffect(link, p?.path) { if (link != null && p != null) img = loadPicture(link, p.path) }
            ZoomablePicture(img, { zoomed = it }, { chrome = !chrome }, p?.title ?: "")
        }
        if (chrome) {
            Row(Modifier.align(Alignment.TopStart).fillMaxWidth().background(Color(0x66000000)).padding(horizontal = 20.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(pic.title, color = Color.White, fontSize = 20.sp)
                    if (pic.sub.isNotBlank()) Text(pic.sub, color = Color(0xFFD0C8B8), fontSize = 15.sp)
                }
                if (pics.size > 1) Text("${page + 1} / ${pics.size}", color = Color(0xFFD0C8B8), fontSize = 15.sp, modifier = Modifier.padding(end = 14.dp))
                OverlayButton("✕  Close") { onClose() }
            }
            if (pic.canAct) Row(Modifier.align(Alignment.BottomEnd).padding(20.dp).clip(RoundedCornerShape(30.dp)).background(Color(0x99000000)).padding(8.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                if (note.isNotBlank()) Text(note, color = Color.White, fontSize = 15.sp, modifier = Modifier.padding(start = 12.dp))
                OverlayButton(if (pic.fav) "♥  Kept" else "♡  Keep", on = pic.fav) {
                    val want = !pic.fav
                    scope.launch {
                        val ok = link?.let { setFavourite(it, pic.snap, want) } ?: false
                        if (ok) { pics = pics.map { if (it.snap == pic.snap) Pic(it.path, it.title, it.sub, it.snap, want, it.canAct) else it }; note = "" } else note = "Couldn't save that."
                    }
                }
                OverlayButton("🗑  Delete", bad = true) { ask = true }
            }
        }
        if (ask) AlertDialog(onDismissRequest = { ask = false },
            title = { Text("Delete this picture for good?") },
            text = { Text("It is removed from the Mac and can't be brought back.") },
            confirmButton = { TextButton({
                ask = false
                scope.launch {
                    val ok = link?.let { deletePicture(it, pic.snap, pic.path.substringAfter("?cam=", "")) } ?: false
                    if (ok) { PictureCache.cache.remove(pic.path); pics = pics.filter { it.snap != pic.snap }; note = ""; zoomed = false } else note = "Couldn't delete it."
                }
            }) { Text("Yes, delete") } },
            dismissButton = { TextButton({ ask = false }) { Text("Cancel") } })
    }
}
