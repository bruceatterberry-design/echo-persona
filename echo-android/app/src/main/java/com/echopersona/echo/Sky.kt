package com.echopersona.echo

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONObject
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

// The tablet's sky pane ("skywatcher"): the Moon and planets over home, from Core's /api/sky (the same data as the Mac's sky.html).
private val SGold = Color(0xFFD8B25A)
private val SGoldLight = Color(0xFFF3D48A)
private val SCream = Color(0xFFEEE6D6)
private val SMuted = Color(0xFFA89F8F)
private val SCard = Color(0xFF1A1611)
private val SLine = Color(0xFF2A3350)
private val SGood = Color(0xFF8FC98F)

private fun bodyColor(n: String) = when (n) {
    "Sun" -> Color(0xFFFFD24A); "Moon" -> Color(0xFFF4F1E6); "Mercury" -> Color(0xFFB9A99A); "Venus" -> Color(0xFFFFF0C0)
    "Mars" -> Color(0xFFE8694A); "Jupiter" -> Color(0xFFE9C9A0); "Saturn" -> Color(0xFFE3D28C); "Uranus" -> Color(0xFF8FE0E0)
    else -> Color(0xFF6F8FF0)
}
private fun bodySize(n: String) = when (n) { "Sun", "Moon" -> 9f; "Venus", "Jupiter" -> 7f; "Mars", "Saturn" -> 6f; "Mercury" -> 5f; else -> 4f }

private fun objectsOf(d: JSONObject): List<JSONObject> = d.optJSONArray("objects")?.let { a -> (0 until a.length()).mapNotNull { a.optJSONObject(it) } } ?: emptyList()

private fun DrawScope.label(text: String, x: Float, y: Float, color: Color, sizeSp: Float, align: android.graphics.Paint.Align = android.graphics.Paint.Align.CENTER, bold: Boolean = false) {
    val p = android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG).apply {
        this.color = android.graphics.Color.argb((color.alpha * 255).toInt(), (color.red * 255).toInt(), (color.green * 255).toInt(), (color.blue * 255).toInt())
        textSize = sizeSp * density; textAlign = align; isFakeBoldText = bold
    }
    drawContext.canvas.nativeCanvas.drawText(text, x, y, p)
}

/** The horizon strip: all the way round you (East at the left edge, South in the middle), up from the horizon to straight overhead. */
@Composable
private fun Panorama(objs: List<JSONObject>) {
    val dirs = listOf("E" to 90, "SE" to 135, "S" to 180, "SW" to 225, "W" to 270, "NW" to 315, "N" to 0, "NE" to 45, "E" to 90)
    Canvas(Modifier.fillMaxWidth().aspectRatio(2.4f).clip(RoundedCornerShape(10.dp)).background(Color(0xFF080C20))) {
        val w = size.width; val h = size.height; val l = 30f * density / 2.6f; val r = w - 10f; val t = 8f; val b = h - 34f
        val y = { alt: Double -> b - (alt.toFloat() / 90f) * (b - t) }
        for (a in listOf(30.0, 60.0)) { drawLine(SLine, Offset(l, y(a)), Offset(r, y(a))); label("${a.toInt()}°", 2f, y(a) + 4f, SMuted, 10f, android.graphics.Paint.Align.LEFT) }
        drawRect(Color(0xFF10140F), Offset(l, b), androidx.compose.ui.geometry.Size(r - l, 14f))
        drawLine(Color(0xFF8A7A50), Offset(l, b), Offset(r, b), strokeWidth = 3f)
        dirs.forEachIndexed { k, (name, _) ->
            val px = l + k / 8f * (r - l)
            drawLine(SLine, Offset(px, t), Offset(px, b + 5f))
            val main = name.length == 1
            label(name, px, b + 28f, if (main) SGoldLight else SMuted, if (main) 15f else 11f, bold = main)
        }
        for (o in objs) {
            if (!o.optBoolean("up")) continue
            val name = o.optString("name"); val az = o.optDouble("az"); val alt = o.optDouble("alt").coerceAtLeast(0.0)
            val px = l + ((((az - 90) % 360) + 360) % 360).toFloat() / 360f * (r - l); val py = y(alt); val rad = bodySize(name) * density / 2.6f
            drawCircle(bodyColor(name).copy(alpha = .18f), rad + 7f, Offset(px, py)); drawCircle(bodyColor(name), rad, Offset(px, py))
            label(name, px.coerceIn(l + 30f, r - 30f), py - rad - 8f, SCream, 12f)
        }
    }
}

/** The all-sky circle: looking straight up, north at the top, east on the left; the rim is the horizon, the middle is overhead. */
@Composable
private fun Dome(objs: List<JSONObject>) {
    Canvas(Modifier.fillMaxWidth().aspectRatio(1f)) {
        val c = Offset(size.width / 2, size.height / 2); val rad = size.width / 2 - 30f
        drawCircle(Color(0xFF0A1030), rad, c); drawCircle(Color(0xFF8A7A50), rad, c, style = Stroke(3f))
        for (f in listOf(1f / 3, 2f / 3)) drawCircle(SLine, rad * f, c, style = Stroke(1.5f))
        drawLine(SLine, Offset(c.x, c.y - rad), Offset(c.x, c.y + rad)); drawLine(SLine, Offset(c.x - rad, c.y), Offset(c.x + rad, c.y))
        val pos = { az: Double, alt: Double -> val rr = rad * (90 - alt.coerceAtLeast(0.0)).toFloat() / 90f; val a = Math.toRadians(az)
            Offset(c.x - rr * sin(a).toFloat(), c.y - rr * cos(a).toFloat()) }
        for ((n, az) in listOf("N" to 0.0, "E" to 90.0, "S" to 180.0, "W" to 270.0)) { val p = pos(az, -6.0); label(n, c.x + (p.x - c.x) * 1.12f, c.y + (p.y - c.y) * 1.12f + 6f, SGoldLight, 16f, bold = true) }
        for (o in objs) {
            if (!o.optBoolean("up")) continue
            val name = o.optString("name"); val p = pos(o.optDouble("az"), o.optDouble("alt")); val rr = (bodySize(name) * density / 2.6f).coerceAtLeast(5f)
            drawCircle(bodyColor(name), rr, p); label(name, p.x + rr + 4f, p.y + 5f, SCream, 11f, android.graphics.Paint.Align.LEFT)
        }
        label("overhead", c.x, c.y + 4f, SMuted, 9f)
    }
}

@Composable
fun SkyView(link: EchoLink?) {
    val ctx = LocalContext.current
    var view by remember { mutableStateOf("auto") }
    var d by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf("") }
    // Reload now and whenever a button changes the view; then every 30 s (the NASA events fill in a few seconds after the question).
    LaunchedEffect(view, link) {
        while (true) {
            try {
                val lk = link
                val j = withContext(Dispatchers.IO) { lk?.http?.getJson("${lk.base}/v1/panel/sky?view=$view", lk.session) }
                if (j != null) { d = j; err = "" } else if (d == null) err = "Echo can't be reached right now."
            } catch (e: Exception) { if (d == null) err = "The sky chart can't be made right now." }
            delay(30_000)
        }
    }
    val sky = d
    if (sky == null) { Text(err.ifBlank { "Looking up the sky…" }, color = if (err.isBlank()) SMuted else Color(0xFFE0B060), fontSize = 16.sp); return }
    val all = objectsOf(sky); val eye = all.filter { it.optBoolean("naked_eye") }
    Text("Over ${sky.optString("place")}", color = SGoldLight, fontSize = 18.sp)
    Text(sky.optString("when") + " · " + (if (sky.optString("state") == "dark") "dark sky" else sky.optString("state")) +
        (if (sky.optString("looking_at") != "now") " · showing ${sky.optString("looking_at")}" else ""), color = SMuted, fontSize = 13.sp)
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for ((v, t) in listOf("auto" to "Now", "evening" to "8 PM", "dawn" to "Before sunrise")) {
            val on = view == v
            Text(t, color = if (on) Color(0xFF1A1405) else SCream, fontSize = 14.sp,
                modifier = Modifier.clip(RoundedCornerShape(18.dp)).background(if (on) SGold else SCard).clickable { view = v }.padding(horizontal = 12.dp, vertical = 7.dp))
        }
    }
    Text(sky.optString("summary"), color = SCream, fontSize = 17.sp, lineHeight = 24.sp)
    Panorama(eye)
    Dome(eye)
    Text("The strip is the horizon all the way round you (E at the left, S in the middle, W, then N), up to straight overhead. The circle is the same sky seen looking straight up, north at the top and east on the left.",
        color = SMuted, fontSize = 13.sp)
    Text("What is up", color = SGoldLight, fontSize = 16.sp)
    all.forEach { o ->
        if (o.optString("name") == "Sun" && !o.optBoolean("up")) return@forEach
        val up = o.optBoolean("up"); val name = o.optString("name")
        Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(SCard)
            .clickable { try { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(o.optString("url"))).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } catch (_: Exception) {} }.padding(10.dp)) {
            Text(name + (if (name == "Moon") " (${sky.optJSONObject("moon")?.optString("phase")?.lowercase()}, ${sky.optJSONObject("moon")?.optInt("lit")}%)" else ""),
                color = if (up) bodyColor(name) else SMuted, fontSize = 16.sp)
            Text(if (up) "${o.optString("dir")} (${o.optDouble("az").roundToInt()}°), ${o.optDouble("alt").roundToInt()}° up" else "Below the horizon",
                color = if (up) SCream else SMuted, fontSize = 14.sp)
            Text("Rises ${o.optString("rise").ifBlank { "—" }} · sets ${o.optString("set").ifBlank { "—" }} · highest ${o.optString("highest")} (${o.optInt("highest_alt")}°)", color = SMuted, fontSize = 13.sp)
            Text(o.optString("fact") + if (o.optBoolean("naked_eye")) "" else " Not visible without optics.", color = SMuted, fontSize = 13.sp)
            Text("$name at NASA", color = SGoldLight, fontSize = 13.sp)
        }
    }
    val evs = sky.optJSONArray("events")
    Text("Skywatching events from NASA", color = SGoldLight, fontSize = 16.sp)
    if (evs == null || evs.length() == 0) Text("Echo is reading NASA's skywatching page… this fills in when it has.", color = SMuted, fontSize = 14.sp)
    else {
        val lab = mapOf("now" to "Tonight / before sunrise", "soon" to "In a day or two", "later" to "Later this month")
        for (i in 0 until evs.length()) evs.optJSONObject(i)?.let { e ->
            Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(SCard).padding(10.dp)) {
                Text(e.optString("when") + ": " + e.optString("what"), color = SCream, fontSize = 15.sp)
                Text(lab[e.optString("bucket")] ?: "", color = SGood, fontSize = 12.sp)
            }
        }
    }
    Text("Source: ${sky.optString("events_title", "NASA Skywatching")}", color = SGoldLight, fontSize = 13.sp,
        modifier = Modifier.clickable { try { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(sky.optString("events_url", "https://science.nasa.gov/skywatching/"))).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } catch (_: Exception) {} })
}
