package com.echopersona.echo

import android.os.Build
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.BlurEffect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.TileMode
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import kotlin.math.abs

/**
 * Several plugins can be active at once (the owner, 2026-11-13). This pane shows them as a carousel: swipe left or right on the strip at the TOP of the pane
 * (the pages themselves keep their own scrolling) and the plugin cards turn like a rotating wheel: the one leaving fades, blurs and swings away while the next
 * one comes in sharp. It is drawn on the GPU (graphicsLayer rotation/alpha/scale, and a RenderEffect blur on Android 12+).
 * With one active plugin there is no strip and nothing changes.
 */
@Composable
fun PluginCarousel(link: EchoLink?, startId: String, talk: Talk, dismiss: () -> Unit, modifier: Modifier = Modifier, host: PluginHost = PluginHost(), startScreen: String = "") {
    val rev by Plugins.rev
    val ids = remember(rev, startId) {
        val ok = Plugins.running.filter { it.optBoolean("enabled", true) && !it.optBoolean("pane_blocked") && it.optJSONObject("card") != null }.map { it.optString("id") }
        if (startId in ok) ok else ok + startId       // the plugin Echo asked for is always there
    }
    if (ids.size <= 1) { PluginPane(link, startId, talk, dismiss, modifier, host, startScreen); return }
    val pager = rememberPagerState(initialPage = ids.indexOf(startId).coerceAtLeast(0)) { ids.size }
    val scope = rememberCoroutineScope()
    val density = LocalDensity.current.density
    LaunchedEffect(startId) { ids.indexOf(startId).takeIf { it >= 0 && it != pager.currentPage }?.let { pager.animateScrollToPage(it) } }   // Echo opens another plugin: the wheel turns to it
    Column(modifier.fillMaxHeight()) {
        val drag = rememberDraggableState { d -> scope.launch { pager.scrollBy(-d) } }
        Row(Modifier.fillMaxWidth().height(52.dp).padding(horizontal = 10.dp).padding(top = 8.dp).clip(androidx.compose.foundation.shape.RoundedCornerShape(14.dp)).background(Color(0xFF1A1611))
            .draggable(drag, Orientation.Horizontal, onDragStopped = { v ->
                val frac = pager.currentPageOffsetFraction
                val target = when { v < -700f -> pager.currentPage + 1; v > 700f -> pager.currentPage - 1; frac > 0.5f -> pager.currentPage + 1; frac < -0.5f -> pager.currentPage - 1; else -> pager.currentPage }
                scope.launch { pager.animateScrollToPage(target.coerceIn(0, ids.size - 1)) }
            }), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
            val here = Plugins.running.firstOrNull { it.optString("id") == ids[pager.currentPage] }
            Text("‹", color = if (pager.currentPage > 0) Gold else Color(0xFF4A4030), fontSize = 28.sp, modifier = Modifier.padding(horizontal = 14.dp))
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(here?.optJSONObject("card")?.optString("title").orEmpty().ifBlank { here?.optString("name").orEmpty() }, color = Gold, fontSize = 16.sp)
                Row(Modifier.padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    ids.indices.forEach { i -> Box(Modifier.size(if (i == pager.currentPage) 9.dp else 6.dp).clip(CircleShape).background(if (i == pager.currentPage) Gold else Color(0xFF6A5C3C))) }
                }
            }
            Text("›", color = if (pager.currentPage < ids.size - 1) Gold else Color(0xFF4A4030), fontSize = 28.sp, modifier = Modifier.padding(horizontal = 14.dp))
        }
        HorizontalPager(pager, Modifier.fillMaxWidth().weight(1f), userScrollEnabled = false, beyondViewportPageCount = 1, key = { ids[it] }) { page ->
            Box(Modifier.fillMaxSize().graphicsLayer {
                val o = (pager.currentPage - page) + pager.currentPageOffsetFraction          // 0 = in front; negative = coming from the right; positive = leaving to the left
                val a = abs(o).coerceAtMost(1f)
                cameraDistance = 14f * density
                transformOrigin = TransformOrigin(if (o < 0) 0f else 1f, 0.5f)
                rotationY = o.coerceIn(-1f, 1f) * 38f
                alpha = 1f - 0.85f * a
                scaleX = 1f - 0.14f * a; scaleY = 1f - 0.14f * a
                if (Build.VERSION.SDK_INT >= 31 && a > 0.02f) renderEffect = BlurEffect(a * 22f, a * 22f, TileMode.Decal)
            }) {
                PluginPane(link, ids[page], talk, dismiss, Modifier.fillMaxSize(), host, if (ids[page] == startId) startScreen else "")
            }
        }
    }
}
