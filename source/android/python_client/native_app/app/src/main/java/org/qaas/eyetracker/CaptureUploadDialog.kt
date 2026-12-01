package org.qaas.eyetracker

import android.app.Activity
import android.app.Dialog
import android.content.Intent
import android.content.res.ColorStateList
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.Window
import android.widget.*

/** Person / run selection shares the history grouping, including paired experiment segments. */
class CaptureUploadDialog(
    private val activity: Activity,
    private val client: CaptureTransferClient,
    records: List<CaptureHistory>,
    private val busyChanged: (Boolean) -> Unit,
    private val closed: () -> Unit
) {
    private val dialog = Dialog(activity)
    private val selected = linkedSetOf<String>()
    private val checks = mutableListOf<CheckBox>()
    private val status = NativeStyle.text(activity, "正在检测 USB 和局域网处理端…")
    private val count = NativeStyle.text(activity, "未选择数据")
    private val progressText = NativeStyle.text(activity, "")
    private val progress = ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal).apply { max = 100 }
    private val targetPicker = Spinner(activity)
    private val upload = NativeStyle.button(activity, "上传", true)
    private val close = NativeStyle.button(activity, "关闭")
    private val help = NativeStyle.row(activity)
    private var snapshot = client.currentSnapshot
    private var displayedTargets = emptyList<CaptureTransferClient.Target>()
    private var changingSelection = false
    private var refreshingTargets = false
    private var busy = false
    private var handle: CaptureTransferClient.UploadHandle? = null
    private var visible = false
    private fun dp(value: Int) = NativeStyle.dp(activity, value)
    private fun size(w: Int, h: Int, weight: Float = 0f) = LinearLayout.LayoutParams(if(w < 0)w else dp(w), if(h < 0)h else dp(h), weight)

    init {
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val card = NativeStyle.column(activity, 24).apply { background = NativeStyle.shape(activity) }
        card.addView(NativeStyle.text(activity, "数据上传", 23f, true), size(-1, 44))
        card.addView(status, size(-1, -2))
        card.addView(targetPicker, size(-1, 48))
        val usb = NativeStyle.button(activity, "USB 连接授权").apply {
            setOnClickListener {
                android.app.AlertDialog.Builder(activity).setTitle("连接电脑 USB")
                    .setMessage("用数据线连接电脑并打开处理端，在开发者选项开启 USB 调试，再在平板上允许这台电脑。局域网已连通时无需此步骤。")
                    .setNegativeButton("取消", null).setPositiveButton("打开设置") { _, _ ->
                        runCatching { activity.startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS)) }
                            .onFailure { activity.startActivity(Intent(Settings.ACTION_SETTINGS)) }
                    }.show()
            }
        }
        help.addView(usb, size(0, 48, 1f));help.addView(NativeStyle.gap(activity, false, 12))
        help.addView(NativeStyle.button(activity, "局域网连接").apply {
            setOnClickListener { android.app.AlertDialog.Builder(activity).setTitle("局域网上传")
                .setMessage("让平板和电脑连接同一局域网，并打开处理端。在处理端点击“允许局域网接收”完成防火墙授权；访客网络或路由器隔离可能阻止连接。连通后此页面会自动更新。")
                .setNegativeButton("知道了", null).setPositiveButton("网络设置") { _, _ ->
                    activity.startActivity(Intent(Settings.ACTION_WIFI_SETTINGS))
                }.show() }
        }, size(0, 48, 1f))
        card.addView(help);card.addView(NativeStyle.gap(activity, true, 16))
        val list = NativeStyle.column(activity)
        val groups = HistoryGrouping.group(records).filter { group -> group.records.all {
            it.acquisitionState !in listOf("recording", "recording_failed") && it.stopReason.isNotBlank()
        } }
        groups.groupBy { it.first.personKey.ifBlank { "id:" + it.first.participantId } }.forEach { (_, runs) ->
            val person = runs.first().first
            val title = listOf(person.participantId, person.participantName).filter { it.isNotBlank() }.joinToString(" · ")
            val section = NativeStyle.column(activity, 12).apply { background = NativeStyle.shape(activity, NativeStyle.lightBlue) }
            val parent = checkbox(title)
            val children = mutableListOf<CheckBox>()
            fun updateParent() {
                val n = runs.count { it.first.path in selected }
                changingSelection = true
                parent.isChecked = n == runs.size
                parent.text = "$title  ($n/${runs.size})"
                parent.contentDescription = "$title，已选 $n 次，共 ${runs.size} 次"
                changingSelection = false
                updateActions()
            }
            section.addView(parent, size(-1, 48))
            runs.forEach { group ->
                val path = group.first.path
                val kind = if(group.first.mode == "test") "测试 ${group.first.number}" else "实验 · ${group.records.size} 段"
                val child = checkbox("${group.startedAt}  $kind").apply {
                    setPadding(dp(24), 0, dp(8), 0)
                    setOnCheckedChangeListener { _, checked ->
                        if(checked)selected.add(path) else selected.remove(path)
                        if(!changingSelection)updateParent()
                    }
                }
                children.add(child);section.addView(child, size(-1, 52))
            }
            parent.setOnCheckedChangeListener { _, checked ->
                if(!changingSelection) {
                    changingSelection = true;children.forEach { it.isChecked = checked };changingSelection = false
                    updateParent()
                }
            }
            list.addView(section);list.addView(NativeStyle.gap(activity, true, 12))
        }
        if(groups.isEmpty())list.addView(NativeStyle.text(activity, "暂无已保存的采集记录"))
        card.addView(ScrollView(activity).apply { addView(list) }, size(-1, 0, 1f))
        card.addView(count, size(-1, 32));card.addView(progressText, size(-1, -2));card.addView(progress, size(-1, 12))
        val footer = NativeStyle.row(activity).apply { gravity = Gravity.END }
        close.setOnClickListener { if(busy) { handle?.cancel();close.isEnabled=false;progressText.text="正在取消…" } else dialog.dismiss() }
        upload.setOnClickListener { runCatching { startUpload() }.onFailure {
            busy=false;busyChanged(false);dialog.setCancelable(true);checks.forEach { check->check.isEnabled=true }
            targetPicker.isEnabled=true;close.text="关闭";close.isEnabled=true
            progressText.text=it.message ?: "无法开始上传";update(client.currentSnapshot)
        } }
        footer.addView(close, size(120, 48));footer.addView(NativeStyle.gap(activity, false, 12));footer.addView(upload, size(160, 48))
        card.addView(NativeStyle.gap(activity, true, 12));card.addView(footer)
        dialog.setContentView(card)
        dialog.setOnDismissListener { visible = false;closed() }
        targetPicker.onItemSelectedListener = object: AdapterView.OnItemSelectedListener {
            override fun onNothingSelected(parent: AdapterView<*>?) {}
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                if(refreshingTargets)return
                displayedTargets.getOrNull(position)?.let { target -> if(target.id != snapshot.selectedTargetId)client.selectTarget(target.id) }
            }
        }
    }

    private fun checkbox(title: String) = CheckBox(activity).apply {
        text=title;textSize=16f;setTextColor(NativeStyle.ink);buttonTintList=ColorStateList.valueOf(NativeStyle.blue)
        minimumHeight=dp(48);checks.add(this)
    }
    fun show() {
        visible=true;dialog.show();dialog.window?.setBackgroundDrawableResource(android.R.color.transparent)
        dialog.window?.setLayout(minOf(dp(1000), activity.resources.displayMetrics.widthPixels-dp(64)),
            minOf(dp(760), activity.resources.displayMetrics.heightPixels-dp(64)))
        update(snapshot)
    }
    fun update(value: CaptureTransferClient.Snapshot) {
        snapshot=value
        if(!visible || busy)return
        displayedTargets=value.targets
        refreshingTargets=true
        val names=value.targets.map { "${it.name} · ${if(it.usb)"USB" else "局域网"}" }
        val prior=(targetPicker.adapter as? ArrayAdapter<*>)
        if(prior==null || (0 until prior.count).map { prior.getItem(it).toString() } != names) {
            targetPicker.adapter=ArrayAdapter(activity, android.R.layout.simple_spinner_dropdown_item, names)
        }
        val index=value.targets.indexOfFirst { it.id==value.selectedTargetId }
        if(index>=0)targetPicker.setSelection(index, false)
        targetPicker.post { refreshingTargets=false }
        status.text=if(index>=0) "已连接 · ${if(value.targets[index].usb)"USB 优先" else "同一局域网"}" else "未连接处理端 · USB 或局域网连通任意一种即可"
        help.visibility=if(index>=0)View.GONE else View.VISIBLE
        targetPicker.visibility=if(value.targets.isEmpty())View.GONE else View.VISIBLE
        updateActions()
    }
    private fun updateActions() {
        count.text="已选 ${selected.size} 次记录"
        upload.isEnabled=!busy && selected.isNotEmpty() && snapshot.targets.any { it.id==snapshot.selectedTargetId }
    }
    private fun startUpload() {
        val target=snapshot.targets.firstOrNull { it.id==snapshot.selectedTargetId } ?: return
        if(selected.isEmpty() || busy)return
        busy=true;busyChanged(true);dialog.setCancelable(false);checks.forEach { it.isEnabled=false }
        targetPicker.isEnabled=false;help.visibility=View.GONE;close.text="取消上传";updateActions()
        handle=client.upload(selected.toList(), target, { value ->
            if(visible) { progress.progress=value.percent;progressText.text="${value.message} · ${value.groupIndex}/${value.groupCount} · ${value.percent}%" }
        }, { result ->
            busy=false;busyChanged(false);handle=null;dialog.setCancelable(true)
            checks.forEach { it.isEnabled=true };targetPicker.isEnabled=true;close.text="关闭";close.isEnabled=true
            if(visible) {
                result.fold(onSuccess={ progress.progress=100;progressText.text="上传完成 · ${it.successCount} 次记录，处理端已解压并载入" },
                    onFailure={ progressText.text=it.message ?: "上传失败，请重试" })
                update(client.currentSnapshot)
            }
        })
    }
    fun dismiss() { handle?.cancel();dialog.dismiss() }
}
