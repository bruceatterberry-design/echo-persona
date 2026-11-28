package com.echopersona.echo

import android.content.Intent
import android.net.Uri
import android.webkit.WebView
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.delay
import org.json.JSONObject

private val DocCream = Color(0xFFEEE6D6)
private val DocMuted = Color(0xFFA89F8F)
private val DocCard = Color(0xFF1A1611)
private val DocGreen = Color(0xFF3F8F5A)
private val DocRed = Color(0xFFE08A70)

/** Open a saved file in the Google app that edits it (Sheets for a table, Docs for a document); the browser if the app isn't installed. */
fun openInGoogleApp(ctx: android.content.Context, link: String, kind: String) {
    val pkg = if (kind == "sheet") "com.google.android.apps.docs.editors.sheets" else "com.google.android.apps.docs.editors.docs"
    val view = Intent(Intent.ACTION_VIEW, Uri.parse(link)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    try { ctx.startActivity(Intent(view).setPackage(pkg)) } catch (_: Exception) {
        try { ctx.startActivity(view) } catch (_: Exception) {} }
}

/**
 * The documents Echo makes for the loved one (Mac side: core/chatdoc.py).
 *  1. "Creating" dialog: says where it will be saved.
 *  2. Full-screen preview with two buttons, Approve / Disapprove. Nothing is saved before Approve.
 *     The first time, it asks her to confirm the Google account (so documents go to the right account), and if Echo isn't
 *     connected to that account yet, a button opens the Google sign-in on the Mac.
 *  3. "Saved" dialog: which folder and which account. Disapprove asks what to change and can redo it.
 */
/** A tap target big enough for a tablet, and a clear "working…" state: nothing ever looks dead. */
private const val NO_ANSWER = "Echo didn't answer. Please check the connection and tap again."

@Composable
fun DocFlow(talk: Talk) {
    val ctx = LocalContext.current
    val p = talk.docPreview
    val id = p?.optString("id").orEmpty()
    val connected = p?.optBoolean("connected") == true
    val confirmed = p?.optBoolean("confirmed") == true
    val account = p?.optString("account").orEmpty()
    val folder = p?.optString("folder").orEmpty().ifBlank { "AI Documents" }
    val appName = if (p?.optString("kind") == "sheet") "Google Sheets" else "Google Docs"
    var asking by remember(id) { mutableStateOf(false) }
    var changes by remember(id) { mutableStateOf("") }
    var keep by remember(id) { mutableStateOf(true) }
    // which button was just pressed ("confirm", "connect"); cleared when Echo answers (the screen changes) or after 8 seconds
    var waiting by remember(id, confirmed, connected) { mutableStateOf<String?>(null) }
    LaunchedEffect(waiting) { if (waiting != null) { delay(8000); if (waiting != null) { waiting = null; talk.docNotice = NO_ANSWER } } }
    // saving to Google can take a while; if nothing comes back in 45 seconds the buttons come back
    LaunchedEffect(talk.docSaving) { if (talk.docSaving) { delay(45000); if (talk.docSaving) { talk.docSaving = false; talk.docNotice = NO_ANSWER } } }

    // "Edit" was chosen: the file is saved, so open it in the Google app that edits it
    talk.docEdit?.let { e -> LaunchedEffect(e) { openInGoogleApp(ctx, e.optString("link"), e.optString("kind")); talk.docEdit = null } }

    // while Echo isn't connected to the Google account yet, ask the Mac now and then (the loved one signs in there)
    LaunchedEffect(id, connected) {
        if (p != null && !connected) while (true) { delay(4000); talk.docSend(JSONObject().put("type", "doc_status").put("id", id)) }
    }

    if (p != null) Column(Modifier.fillMaxSize().background(Ink).safeDrawingPadding().padding(16.dp)) {
        Text("Check your document", color = DocMuted, fontSize = 16.sp)
        Text(p.optString("title"), color = DocCream, fontSize = 24.sp, fontWeight = FontWeight.SemiBold, maxLines = 2)
        Text("Will be saved to: Google Drive › $folder  ($account)", color = GoldLight, fontSize = 16.sp, modifier = Modifier.padding(top = 4.dp, bottom = 8.dp))
        if (!confirmed) Column(Modifier.fillMaxWidth().padding(bottom = 8.dp).clip(RoundedCornerShape(14.dp)).background(DocCard)
            .border(1.dp, Gold, RoundedCornerShape(14.dp)).padding(12.dp)) {
            Text("Is this your Google account?", color = DocCream, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
            Text(account.ifBlank { "(no account set)" }, color = GoldLight, fontSize = 20.sp, modifier = Modifier.padding(vertical = 4.dp))
            Text("Echo will save the documents you approve into the “$folder” folder of this account, and nowhere else.", color = DocMuted, fontSize = 15.sp)
            Row(Modifier.padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button({ waiting = "confirm"; talk.docNotice = ""; talk.docSend(JSONObject().put("type", "doc_account").put("id", id).put("ok", true)) },
                    Modifier.heightIn(min = 56.dp), enabled = account.isNotBlank() && waiting == null,
                    colors = ButtonDefaults.buttonColors(containerColor = Gold, contentColor = Ink)) {
                    Text(if (waiting == "confirm") "Confirming…" else "Yes, that's mine", fontSize = 18.sp) }
                OutlinedButton({ waiting = "confirm"; talk.docNotice = ""; talk.docSend(JSONObject().put("type", "doc_account").put("id", id).put("ok", false)) },
                    Modifier.heightIn(min = 56.dp), enabled = waiting == null) { Text("No, it's not", color = DocRed, fontSize = 18.sp) }
            }
        } else if (!connected) Column(Modifier.fillMaxWidth().padding(bottom = 8.dp).clip(RoundedCornerShape(14.dp)).background(DocCard)
            .border(1.dp, Gold, RoundedCornerShape(14.dp)).padding(12.dp)) {
            Text("Echo isn't connected to $account yet.", color = DocCream, fontSize = 17.sp)
            Text("Signing in happens once, on the Mac. Tap the button and sign in there. This screen updates by itself.", color = DocMuted, fontSize = 15.sp)
            Button({ waiting = "connect"; talk.docNotice = ""; talk.docSend(JSONObject().put("type", "doc_connect").put("id", id)) },
                Modifier.padding(top = 8.dp).heightIn(min = 56.dp), enabled = waiting == null,
                colors = ButtonDefaults.buttonColors(containerColor = Gold, contentColor = Ink)) {
                Text(if (waiting == "connect") "Opening on the Mac…" else "Sign in on the Mac", fontSize = 18.sp) }
        }
        if (talk.docNotice.isNotBlank()) Text(talk.docNotice, color = Color(0xFFE0B060), fontSize = 16.sp, modifier = Modifier.padding(bottom = 6.dp))
        AndroidView({ c -> WebView(c).apply { settings.javaScriptEnabled = false; setBackgroundColor(android.graphics.Color.WHITE) } },
            Modifier.weight(1f).fillMaxWidth().clip(RoundedCornerShape(12.dp)),
            update = { w -> if (w.tag != id) { w.tag = id; w.loadDataWithBaseURL(null, p.optString("html"), "text/html", "utf-8", null) } })
        Spacer(Modifier.height(10.dp))
        Row(Modifier.fillMaxWidth().padding(bottom = 10.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            OutlinedButton({ asking = true }, Modifier.weight(1f).heightIn(min = 56.dp), enabled = !talk.docSaving) {
                Text("Ask Echo to change it", color = GoldLight, fontSize = 16.sp) }
            OutlinedButton({ talk.docNotice = ""; talk.docSaving = true; talk.docSend(JSONObject().put("type", "doc_decision").put("id", id).put("approve", true).put("edit", true)) },
                Modifier.weight(1f).heightIn(min = 56.dp), enabled = connected && confirmed && !talk.docSaving) {
                Text("Edit in $appName", color = GoldLight, fontSize = 16.sp) }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            OutlinedButton({ talk.docNotice = ""; talk.docSend(JSONObject().put("type", "doc_decision").put("id", id).put("approve", false)) },
                Modifier.weight(1f).heightIn(min = 64.dp), enabled = !talk.docSaving) { Text("Disapprove", color = DocRed, fontSize = 22.sp) }
            Button({ talk.docNotice = ""; talk.docSaving = true; talk.docSend(JSONObject().put("type", "doc_decision").put("id", id).put("approve", true)) },
                Modifier.weight(1f).heightIn(min = 64.dp), enabled = connected && confirmed && !talk.docSaving,
                colors = ButtonDefaults.buttonColors(containerColor = DocGreen, contentColor = Color.White)) {
                Text(if (talk.docSaving) "Saving…" else "Approve", fontSize = 22.sp) }
        }
        if (!(connected && confirmed)) Text("Approve and Edit turn on after the Google account is confirmed and connected.", color = DocMuted, fontSize = 14.sp,
            modifier = Modifier.padding(top = 6.dp))
        if (asking) AlertDialog(onDismissRequest = { asking = false }, containerColor = DocCard,
            title = { Text("What should Echo change?", color = DocCream) },
            text = { Column { Text("Echo will make a new version for you to check. This one won't be saved.", color = DocMuted, fontSize = 15.sp)
                OutlinedTextField(changes, { changes = it }, Modifier.fillMaxWidth().padding(top = 8.dp), placeholder = { Text("For example: add a column for notes") })
                RememberRow(keep) { keep = it } } },
            dismissButton = { TextButton({ asking = false }, Modifier.heightIn(min = 48.dp)) { Text("Cancel", color = DocMuted, fontSize = 17.sp) } },
            confirmButton = { TextButton({ talk.docSend(JSONObject().put("type", "doc_redo").put("id", id).put("changes", changes.ifBlank { "try again" }).put("remember", keep)); asking = false; talk.docPreview = null },
                Modifier.heightIn(min = 48.dp), enabled = changes.isNotBlank()) { Text("Make the change", color = Gold, fontSize = 17.sp) } })
    }

    // 1. creating: where it is going (replaced by the preview when ready)
    talk.docStarted?.takeIf { p == null }?.let { s ->
        AlertDialog(onDismissRequest = { talk.docStarted = null }, containerColor = DocCard,
            title = { Text("Creating your document", color = DocCream) },
            text = { Text("Echo is making it now. When you approve it, it will be saved to the “${s.optString("folder").ifBlank { "AI Documents" }}” folder in your Google account ${s.optString("account")}.", color = DocMuted, fontSize = 17.sp) },
            confirmButton = { TextButton({ talk.docStarted = null }, Modifier.heightIn(min = 48.dp)) { Text("OK", color = Gold, fontSize = 18.sp) } })
    }
    // 3a. saved
    talk.docSaved?.let { s ->
        AlertDialog(onDismissRequest = { talk.docSaved = null }, containerColor = DocCard,
            title = { Text("Saved", color = DocCream) },
            text = { Text("“${s.optString("name")}” was saved to the “${s.optString("folder")}” folder in Google Drive (${s.optString("account")}).", color = DocMuted, fontSize = 17.sp) },
            dismissButton = { s.optString("link").takeIf { it.isNotBlank() }?.let { link ->
                TextButton({ talk.docSaved = null; openInGoogleApp(ctx, link, s.optString("kind")) }, Modifier.heightIn(min = 48.dp)) {
                    Text(if (s.optString("kind") == "sheet") "Edit in Google Sheets" else "Edit in Google Docs", color = Gold, fontSize = 17.sp) } } },
            confirmButton = { TextButton({ talk.docSaved = null }, Modifier.heightIn(min = 48.dp)) { Text("OK", color = Gold, fontSize = 18.sp) } })
    }
    // 3b. disapproved: nothing was saved; offer a redo with changes
    talk.docDiscarded?.let { did ->
        var why by remember(did) { mutableStateOf("") }
        var keep2 by remember(did) { mutableStateOf(true) }
        AlertDialog(onDismissRequest = { talk.docDiscarded = null }, containerColor = DocCard,
            title = { Text("Not saved", color = DocCream) },
            text = { Column { Text("Nothing was saved. What should I change?", color = DocMuted, fontSize = 17.sp)
                OutlinedTextField(why, { why = it }, Modifier.fillMaxWidth().padding(top = 8.dp), placeholder = { Text("For example: make it shorter") })
                RememberRow(keep2) { keep2 = it } } },
            dismissButton = { TextButton({ talk.docDiscarded = null }, Modifier.heightIn(min = 48.dp)) { Text("No thanks", color = DocMuted, fontSize = 17.sp) } },
            confirmButton = { TextButton({ talk.docSend(JSONObject().put("type", "doc_redo").put("id", did).put("changes", why.ifBlank { "try again" }).put("remember", keep2)); talk.docDiscarded = null },
                Modifier.heightIn(min = 48.dp)) { Text("Redo it", color = Gold, fontSize = 18.sp) } })
    }
    // an error or notice while no preview is open
    if (p == null && talk.docNotice.isNotBlank()) AlertDialog(onDismissRequest = { talk.docNotice = "" }, containerColor = DocCard,
        title = { Text("Echo", color = DocCream) }, text = { Text(talk.docNotice, color = DocMuted, fontSize = 17.sp) },
        confirmButton = { TextButton({ talk.docNotice = "" }, Modifier.heightIn(min = 48.dp)) { Text("OK", color = Gold, fontSize = 18.sp) } })
}

@Composable
private fun RememberRow(on: Boolean, set: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(top = 8.dp).clickable { set(!on) }, verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
        Checkbox(on, { set(it) }, colors = CheckboxDefaults.colors(checkedColor = Gold, checkmarkColor = Ink))
        Text("Remember this for next time", color = DocCream, fontSize = 16.sp)
    }
}
