package com.echopersona.echo

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Outline
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.cos
import kotlin.math.sin

/** A regular octagon: the stop sign. */
private val Octagon = object : Shape {
    override fun createOutline(size: androidx.compose.ui.geometry.Size, layoutDirection: LayoutDirection, density: Density): Outline {
        val r = size.minDimension / 2f; val c = Offset(size.width / 2f, size.height / 2f)
        val p = Path()
        for (i in 0 until 8) {
            val a = Math.toRadians(22.5 + 45.0 * i).toFloat()
            val x = c.x + r * cos(a) / cos(Math.toRadians(22.5)).toFloat(); val y = c.y + r * sin(a) / cos(Math.toRadians(22.5)).toFloat()
            if (i == 0) p.moveTo(x, y) else p.lineTo(x, y)
        }
        p.close(); return Outline.Generic(p)
    }
}

/**
 * the owner, 2026-11-13: a red STOP sign (bottom right, under the ring) that stops Echo working on a message and clears the request, and a small MUTE button
 * beside it that silences his voice on this tablet (a runaway chat). Mute holds until it is tapped again.
 */
@Composable
fun StopMute(talk: Talk, modifier: Modifier = Modifier) {
    val speaking by talk.speaker.speaking.collectAsState()
    val working = talk.waiting || speaking
    Row(modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
        Box(Modifier.size(46.dp).clip(CircleShape).background(if (talk.muted) Color(0xFF5A1D1D) else Color(0xFF241E15))
            .border(BorderStroke(1.5.dp, if (talk.muted) Color(0xFFE05555) else Color(0xFF6A5C3C)), CircleShape)
            .semantics { contentDescription = if (talk.muted) "Unmute Echo's voice" else "Mute Echo's voice" }
            .clickable { talk.muteVoice(!talk.muted) }, contentAlignment = Alignment.Center) {
            Text(if (talk.muted) "🔇" else "🔊", fontSize = 20.sp)
        }
        Box(Modifier.size(68.dp).alpha(if (working) 1f else 0.45f).clip(Octagon).background(Color(0xFFC62828))
            .border(BorderStroke(3.dp, Color(0xFFFFFFFF)), Octagon)
            .semantics { contentDescription = "Stop Echo and clear the request" }
            .clickable { talk.stopAll() }, contentAlignment = Alignment.Center) {
            Text("STOP", color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.ExtraBold, letterSpacing = 0.5.sp)
        }
    }
}
