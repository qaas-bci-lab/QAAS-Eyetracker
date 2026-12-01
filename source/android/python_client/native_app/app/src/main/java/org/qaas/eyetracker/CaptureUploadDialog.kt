package org.qaas.eyetracker

import android.app.Activity
import android.app.Dialog
import android.content.Intent
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.provider.Settings
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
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
    private val dialog=Dialog(activity)
    private val selected=linkedSetOf<String>()
    private val checks=mutableListOf<CheckBox>()
    private val status=text("正在检测电脑连接…",13f,true)
    private val statusDot=View(activity)
    private val count=text("已选 0 条记录",12f).apply { setTextColor(NativeStyle.muted) }
    private val progressText=text("",12f)
    private val progress=ProgressBar(activity,null,android.R.attr.progressBarStyleHorizontal).apply {
        max=100;progressTintList=ColorStateList.valueOf(NativeStyle.blue)
    }
    private val progressPanel=NativeStyle.column(activity).apply { visibility=View.GONE }
    private val resultText=text("",12f).apply { visibility=View.GONE }
    private val targetPicker=Spinner(activity).apply { contentDescription="upload.target";setBackgroundColor(Color.TRANSPARENT) }
    private val targetBox=NativeStyle.row(activity)
    private val upload=NativeStyle.button(activity,"上传",true).apply {
        contentDescription="upload.send";NativeStyle.decorateButton(this,"upload","primary")
    }
    private val close=NativeStyle.button(activity,"关闭").apply {
        contentDescription="upload.close";NativeStyle.decorateButton(this,"","outline")
    }
    private val dismissButton=NativeStyle.closeButton(activity) { if(!busy)dialog.dismiss() }
    private val help=NativeStyle.row(activity)
    private lateinit var contentScroll:ScrollView
    private var snapshot=client.currentSnapshot
    private var displayedTargets=emptyList<CaptureTransferClient.Target>()
    private var changingSelection=false
    private var refreshingTargets=false
    private var busy=false
    private var handle:CaptureTransferClient.UploadHandle?=null
    private var visible=false
    private fun dp(value:Int)=NativeStyle.dp(activity,value)
    private fun text(value:String,size:Float=14f,bold:Boolean=false)=NativeStyle.text(activity,value,size,bold)
    private fun size(w:Int,h:Int,weight:Float=0f)=LinearLayout.LayoutParams(if(w<0)w else dp(w),if(h<0)h else dp(h),weight)
    private fun gap(parent:LinearLayout,amount:Int=12) { parent.addView(NativeStyle.gap(activity,true,amount)) }
    private fun space(parent:LinearLayout,amount:Int=10) { parent.addView(NativeStyle.gap(activity,false,amount)) }

    init {
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val card=NativeStyle.column(activity).apply { background=NativeStyle.shape(activity,NativeStyle.surface,18);clipToOutline=true }
        val header=NativeStyle.row(activity).apply { setPadding(dp(22),dp(10),dp(22),dp(10)) }
        val heading=NativeStyle.column(activity)
        heading.addView(text("数据上传",22f,true),size(-1,30))
        heading.addView(text("将采集记录发送到已连接的电脑",12f).apply { setTextColor(NativeStyle.muted) },size(-1,22))
        header.addView(heading,size(0,-2,1f));header.addView(dismissButton,size(40,40))
        card.addView(header);card.addView(NativeStyle.divider(activity))
        // The entire body scrolls together; the footer remains pinned below it.
        // The scroll helper owns the final 12dp gutter, keeping content aligned.
        val body=NativeStyle.column(activity).apply { setPadding(dp(22),dp(16),dp(10),dp(16)) }
        val connection=NativeStyle.row(activity).apply {
            background=NativeStyle.shape(activity,Color.rgb(242,246,251),9);setPadding(dp(12),0,dp(12),0)
        }
        connection.addView(statusDot,size(6,6));space(connection,8)
        connection.addView(status,size(0,48,1f))
        targetBox.addView(targetPicker,size(0,48,1f))
        targetBox.addView(NativeStyle.icon(activity,"chevron-down",14,NativeStyle.ink),size(16,24))
        connection.addView(targetBox,size(0,48,1f));body.addView(connection,size(-1,48));gap(body,12)
        buildConnectionHelp();body.addView(help,size(-1,-2))
        val list=NativeStyle.column(activity)
        val groups=HistoryGrouping.group(records).filter { group -> group.records.all {
            it.acquisitionState !in listOf("recording","recording_failed") && it.stopReason.isNotBlank()
        } }
        groups.groupBy { it.first.personKey.ifBlank { "id:"+it.first.participantId } }.forEach { (_,runs) ->
            val person=runs.first().first
            val title=listOf(person.participantId,person.participantName).filter { it.isNotBlank() }.joinToString(" / ")
            val section=NativeStyle.column(activity).apply { background=NativeStyle.shape(activity,NativeStyle.surface,10);clipToOutline=true }
            val personRow=NativeStyle.row(activity).apply { setPadding(dp(8),0,dp(14),0);setBackgroundColor(NativeStyle.lightBlue) }
            val parent=checkbox("$title，全部记录")
            val children=mutableListOf<CheckBox>()
            val tally=text("${runs.size} 条记录",12f).apply { setTextColor(NativeStyle.muted) }
            fun updateParent() {
                val n=runs.count { it.first.path in selected }
                changingSelection=true;parent.isChecked=n==runs.size;changingSelection=false
                parent.contentDescription="$title，已选 $n 条，共 ${runs.size} 条"
                tally.text=if(n==0)"${runs.size} 条记录" else "$n / ${runs.size} 条已选"
                updateActions()
            }
            personRow.addView(parent,size(40,48));personRow.addView(NativeStyle.icon(activity,"person",18),size(22,24));space(personRow,10)
            personRow.addView(text(title,15f,true).apply { maxLines=1;ellipsize=TextUtils.TruncateAt.END },size(0,48,1f))
            space(personRow,12);personRow.addView(tally,size(-2,48))
            personRow.setOnClickListener { if(parent.isEnabled)parent.isChecked=!parent.isChecked }
            section.addView(personRow,size(-1,48))
            runs.forEach { group ->
                section.addView(NativeStyle.divider(activity))
                val path=group.first.path
                val kind=if(group.first.mode=="test")"测试 ${group.first.number}" else "实验 ${group.records.size} 段"
                val date=group.startedAt.replace('T',' ').take(19)
                val child=checkbox("$title，$date，$kind").apply {
                    setOnCheckedChangeListener { _,checked ->
                        if(checked)selected.add(path) else selected.remove(path)
                        if(!changingSelection)updateParent()
                    }
                }
                children.add(child)
                val line=NativeStyle.row(activity).apply { setPadding(dp(8),dp(6),dp(14),dp(6)) }
                line.addView(child,size(40,48))
                line.addView(NativeStyle.icon(activity,if(group.first.mode=="test")"test" else "experiment",18),size(22,24));space(line,10)
                val detail=NativeStyle.column(activity)
                detail.addView(text(date,13f,true),size(-1,24))
                detail.addView(text(kind,12f).apply { setTextColor(NativeStyle.muted) },size(-1,22))
                line.addView(detail,size(0,-2,1f))
                line.setOnClickListener { if(child.isEnabled)child.isChecked=!child.isChecked }
                section.addView(line,size(-1,62))
            }
            parent.setOnCheckedChangeListener { _,checked ->
                if(!changingSelection) {
                    changingSelection=true;children.forEach { it.isChecked=checked };changingSelection=false
                    updateParent()
                }
            }
            list.addView(section);gap(list,12)
        }
        if(groups.isEmpty())list.addView(text("暂无已保存的采集记录",14f).apply { gravity=Gravity.CENTER;setPadding(0,dp(24),0,dp(24)) })
        body.addView(list,size(-1,-2));gap(body,4)
        val local=NativeStyle.row(activity).apply {
            background=NativeStyle.shape(activity,NativeStyle.lightBlue,9);setPadding(dp(14),dp(10),dp(14),dp(10))
        }
        local.addView(NativeStyle.icon(activity,"shield",20),size(24,28));space(local,12)
        val notice=NativeStyle.column(activity)
        notice.addView(text("本地网络传输",13f,true).apply { setTextColor(NativeStyle.blue) },size(-1,23))
        notice.addView(text("数据仅发送到你选中的电脑，不经过互联网",11f).apply { setTextColor(NativeStyle.muted) },size(-1,22))
        local.addView(notice,size(0,-2,1f));body.addView(local,size(-1,-2))
        progressPanel.setPadding(0,dp(12),0,0)
        resultText.setPadding(0,dp(12),0,0)
        progressPanel.addView(progressText,size(-1,26));progressPanel.addView(progress,size(-1,8))
        body.addView(progressPanel,size(-1,-2));body.addView(resultText,size(-1,-2))
        contentScroll=NativeStyle.scroll(activity,body)
        card.addView(contentScroll,size(-1,0,1f));card.addView(NativeStyle.divider(activity))
        val footer=NativeStyle.row(activity).apply { setPadding(dp(22),dp(12),dp(22),dp(12));setBackgroundColor(Color.rgb(248,251,255)) }
        footer.addView(count,size(0,44,1f))
        close.setOnClickListener { if(busy) { handle?.cancel();close.isEnabled=false;progressText.text="正在取消…" } else dialog.dismiss() }
        upload.setOnClickListener { runCatching { startUpload() }.onFailure {
            finishBusy();resultText.text=it.message ?: "无法开始上传";resultText.visibility=View.VISIBLE;update(client.currentSnapshot)
            resultText.post { contentScroll.smoothScrollTo(0,resultText.top) }
        } }
        footer.addView(close,size(88,44));space(footer,8);footer.addView(upload,size(100,44))
        card.addView(footer);dialog.setContentView(card)
        dialog.setOnDismissListener { visible=false;closed() }
        targetPicker.onItemSelectedListener=object:AdapterView.OnItemSelectedListener {
            override fun onNothingSelected(parent:AdapterView<*>?) {}
            override fun onItemSelected(parent:AdapterView<*>?,view:View?,position:Int,id:Long) {
                if(refreshingTargets)return
                displayedTargets.getOrNull(position)?.let { target -> if(target.id!=snapshot.selectedTargetId)client.selectTarget(target.id) }
            }
        }
    }

    private fun buildConnectionHelp() {
        help.setPadding(0,0,0,dp(12))
        val usb=NativeStyle.button(activity,"USB 连接授权").apply {
            NativeStyle.decorateButton(this,"usb","outline")
            setOnClickListener {
                android.app.AlertDialog.Builder(activity).setTitle("连接电脑 USB")
                    .setMessage("用数据线连接电脑并打开处理端，在开发者选项开启 USB 调试，再在平板上允许这台电脑。局域网已连通时无需此步骤。")
                    .setNegativeButton("取消",null).setPositiveButton("打开设置") { _,_ ->
                        runCatching { activity.startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS)) }
                            .onFailure { activity.startActivity(Intent(Settings.ACTION_SETTINGS)) }
                    }.show()
            }
        }
        help.addView(usb,size(0,44,1f));space(help,10)
        help.addView(NativeStyle.button(activity,"局域网连接").apply {
            NativeStyle.decorateButton(this,"network","outline")
            setOnClickListener { android.app.AlertDialog.Builder(activity).setTitle("局域网上传")
                .setMessage("让平板和电脑连接同一局域网，并打开处理端。在处理端点击“允许局域网接收”完成防火墙授权；访客网络或路由器隔离可能阻止连接。连通后此页面会自动更新。")
                .setNegativeButton("知道了",null).setPositiveButton("网络设置") { _,_ -> activity.startActivity(Intent(Settings.ACTION_WIFI_SETTINGS)) }.show() }
        },size(0,44,1f))
    }
    private fun checkbox(description:String)=CheckBox(activity).apply {
        contentDescription=description
        buttonTintList=ColorStateList(arrayOf(intArrayOf(android.R.attr.state_checked),intArrayOf()),intArrayOf(NativeStyle.blue,NativeStyle.border))
        minimumHeight=dp(48);setPadding(0,0,0,0);checks.add(this)
    }
    fun show() {
        visible=true;dialog.show();dialog.window?.setBackgroundDrawableResource(android.R.color.transparent)
        dialog.window?.setDimAmount(.58f)
        val display=activity.resources.displayMetrics
        dialog.window?.setLayout((display.widthPixels*.84f).toInt(),
            (display.heightPixels*.86f).toInt().coerceAtMost(display.heightPixels-dp(48)))
        update(snapshot)
    }
    fun update(value:CaptureTransferClient.Snapshot) {
        snapshot=value
        if(!visible || busy)return
        displayedTargets=value.targets;refreshingTargets=true
        val names=value.targets.map { it.name }
        val prior=targetPicker.adapter as? ArrayAdapter<*>
        if(prior==null || (0 until prior.count).map { prior.getItem(it).toString() }!=names) {
            targetPicker.adapter=object:ArrayAdapter<String>(activity,android.R.layout.simple_spinner_dropdown_item,names) {
                override fun getView(position:Int,convertView:View?,parent:ViewGroup):View=super.getView(position,convertView,parent).apply {
                    (this as? TextView)?.apply { textSize=13f;setTextColor(NativeStyle.ink);gravity=Gravity.END or Gravity.CENTER_VERTICAL;setPadding(dp(8),0,dp(8),0);maxLines=1;ellipsize=TextUtils.TruncateAt.END }
                }
            }
        }
        val index=value.targets.indexOfFirst { it.id==value.selectedTargetId }
        if(index>=0)targetPicker.setSelection(index,false)
        targetPicker.post { refreshingTargets=false }
        val connected=index>=0
        status.text=if(connected)"已连接，${if(value.targets[index].usb)"USB 优先" else "同一局域网"}" else "未连接，USB 或局域网任一连通即可"
        statusDot.background=GradientDrawable().apply { shape=GradientDrawable.OVAL;setColor(if(connected)Color.rgb(32,175,143) else NativeStyle.muted) }
        help.visibility=if(connected)View.GONE else View.VISIBLE
        targetBox.visibility=if(value.targets.isEmpty())View.GONE else View.VISIBLE
        updateActions()
    }
    private fun updateActions() {
        count.text="已选 ${selected.size} 条记录"
        upload.isEnabled=!busy && selected.isNotEmpty() && snapshot.targets.any { it.id==snapshot.selectedTargetId }
        NativeStyle.decorateButton(upload,"upload","primary")
    }
    private fun finishBusy() {
        busy=false;busyChanged(false);handle=null;dialog.setCancelable(true)
        checks.forEach { it.isEnabled=true };targetPicker.isEnabled=true;close.text="关闭";close.isEnabled=true
        dismissButton.isEnabled=true;dismissButton.alpha=1f;progressPanel.visibility=View.GONE
    }
    private fun startUpload() {
        val target=snapshot.targets.firstOrNull { it.id==snapshot.selectedTargetId } ?: return
        if(selected.isEmpty() || busy)return
        busy=true;busyChanged(true);dialog.setCancelable(false);checks.forEach { it.isEnabled=false }
        targetPicker.isEnabled=false;help.visibility=View.GONE;close.text="取消上传";dismissButton.isEnabled=false;dismissButton.alpha=.4f
        resultText.visibility=View.GONE;progress.progress=0;progressPanel.visibility=View.VISIBLE;updateActions()
        progressPanel.post { contentScroll.smoothScrollTo(0,progressPanel.top) }
        handle=client.upload(selected.toList(),target,{ value ->
            if(visible) { progress.progress=value.percent;progressText.text="${value.message} · ${value.groupIndex}/${value.groupCount} · ${value.percent}%" }
        },{ result ->
            finishBusy()
            if(visible) {
                resultText.visibility=View.VISIBLE
                result.fold(onSuccess={ resultText.text="上传完成 · ${it.successCount} 次记录，处理端已解压并载入" },
                    onFailure={ resultText.text=it.message ?: "上传失败，请重试" })
                update(client.currentSnapshot)
                resultText.post { contentScroll.smoothScrollTo(0,resultText.top) }
            }
        })
    }
    fun dismiss() { handle?.cancel();dialog.dismiss() }
}
