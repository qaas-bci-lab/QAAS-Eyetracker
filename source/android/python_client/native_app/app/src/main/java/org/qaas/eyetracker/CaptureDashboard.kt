package org.qaas.eyetracker

import android.app.Activity
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.StatFs
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.widget.*
import java.util.Locale

/** A centered capture form with a separate, live device-status row at the bottom. */
class CaptureDashboard(
    private val activity:Activity,
    private val state:CaptureState,
    private val action:(String)->Unit,
    private val personSelected:(String)->Unit,
    private val schemeSelected:(String)->Unit
):LinearLayout(activity) {
    private fun dp(n:Int)=NativeStyle.dp(activity,n)
    private fun lp(w:Int=-1,h:Int=-2,weight:Float=0f)=LayoutParams(if(w<0)w else dp(w),if(h<0)h else dp(h),weight)
    private fun text(value:String,size:Float=14f,bold:Boolean=false)=NativeStyle.text(activity,value,size,bold)
    private fun col(padding:Int=0)=NativeStyle.column(activity,padding)
    private fun row()=NativeStyle.row(activity)
    private fun gap(parent:LinearLayout,n:Int=12){parent.addView(NativeStyle.gap(activity,true,n))}
    private fun space(parent:LinearLayout,n:Int=12){parent.addView(NativeStyle.gap(activity,false,n))}
    private fun muted(value:String,size:Float=12f)=text(value,size).apply{setTextColor(NativeStyle.muted)}
    private fun button(caption:String,key:String,icon:String,tone:String="outline")=
        NativeStyle.button(activity,caption,tone=="primary").apply{
            contentDescription=key
            NativeStyle.decorateButton(this,icon,tone)
            setOnClickListener{action(key)}
        }
    private val cameraName=text("正在读取",11f,true).apply{setSingleLine(true);ellipsize=TextUtils.TruncateAt.END}
    private val cameraCheck=NativeStyle.icon(activity,"check",14,Color.rgb(5,169,126)).apply{visibility=View.INVISIBLE}
    private val connection=text("采集端未连接",11f,true).apply{setSingleLine(true)}
    private val connectionDot=View(activity)
    private val ready=NativeStyle.badge(activity,"请选择人员")
    private var cameraAvailable=false
    private var currentPerson=state.selectedParticipantId

    init {
        orientation=VERTICAL
        fitsSystemWindows=true
        setBackgroundColor(NativeStyle.background)
        val header=row().apply{setPadding(dp(28),dp(10),dp(28),dp(10));setBackgroundColor(Color.WHITE)}
        header.addView(NativeStyle.icon(activity,"eye",38),lp(38,38));space(header,14)
        val brand=col()
        brand.addView(text("QAAS-Eyetracker",23f,true));gap(brand,6)
        brand.addView(muted("眼动采集工作台",11f))
        header.addView(brand,lp(0,-2,1f))
        header.addView(button("历史记录","home.history","history"),lp(100,40));space(header,8)
        header.addView(button("数据上传","home.upload","upload"),lp(100,40));space(header,8)
        header.addView(button("设置","home.settings","settings"),lp(80,40))
        addView(header,lp(-1,72));addView(NativeStyle.divider(activity))

        val body=col().apply{setPadding(dp(30),dp(20),dp(30),dp(24))}
        val workspace=row().apply{gravity=Gravity.TOP;contentDescription="home.capture-group"}
        val nav=col()
        listOf("experiment" to "实验","test" to "测试").forEachIndexed{index,(mode,caption)->
            if(index>0)gap(nav,10)
            nav.addView(button(caption,"nav.$mode",mode,if(state.mode==mode)"primary" else "outline"),lp(-1,44))
        }
        workspace.addView(nav,lp(120,-2));space(workspace,18)
        val main=col(26).apply{
            background=NativeStyle.shape(activity,Color.WHITE,14)
            elevation=dp(1).toFloat()
            contentDescription="home.capture-card"
        }
        val heading=row()
        heading.addView(text(if(state.mode=="test")"测试" else "实验",26f,true),lp(0,36,1f))
        heading.addView(ready)
        main.addView(heading);gap(main,24)

        main.addView(muted("人员"),lp(-1,22))
        val people=state.people.toList()
        val person=NativeStyle.spinner(activity,
            listOf("请选择人员")+people.map{listOf(it.name,it.id).filter(String::isNotBlank).joinToString(" ")},
            people.indexOfFirst{it.id==currentPerson}+1).apply{contentDescription="home.participant"}
        person.onItemSelectedListener=selected{position->
            val id=people.getOrNull(position-1)?.id ?: ""
            currentPerson=id;personSelected(id);refreshReady()
        }
        val personRow=row()
        personRow.addView(person,lp(0,44,1f));space(personRow,10)
        personRow.addView(button("新增","home.add-person","plus"),lp(76,44));space(personRow,10)
        personRow.addView(button("管理","home.people","manage"),lp(76,44))
        main.addView(personRow);gap(main,16)

        main.addView(muted("方案"),lp(-1,22))
        val schemes=state.schemesForMode().toList()
        val chosen=state.schemeForMode()
        val plans=NativeStyle.spinner(activity,schemes.map{it.displayName(state.mode)},
            schemes.indexOfFirst{it.id==chosen.id}.coerceAtLeast(0)).apply{contentDescription="home.scheme"}
        plans.onItemSelectedListener=selected{position->schemes.getOrNull(position)?.let{schemeSelected(it.id)}}
        val planRow=row()
        planRow.addView(plans,lp(0,44,1f));space(planRow,10)
        planRow.addView(button("编辑","home.edit-scheme","settings"),lp(76,44));space(planRow,10)
        planRow.addView(button("管理","home.schemes","manage"),lp(76,44))
        main.addView(planRow);gap(main,24)
        main.addView(button(if(state.mode=="test")"开始测试" else "开始实验","home.start","play","primary").apply{textSize=18f},lp(-1,50))
        workspace.addView(main,lp(0,-2,1f))

        // Center the navigation and capture card together; scroll only on short windows.
        val stage=col().apply{gravity=Gravity.CENTER_VERTICAL;addView(workspace,lp(-1,-2))}
        val scroll=ScrollView(activity).apply{
            isFillViewport=true
            scrollBarStyle=View.SCROLLBARS_OUTSIDE_OVERLAY
            addView(stage,android.view.ViewGroup.LayoutParams(-1,-1))
        }
        body.addView(scroll,lp(-1,0,1f));gap(body,18)

        val footer=row().apply{contentDescription="home.status-row"}
        val connectionCard=row().apply{
            setPadding(dp(10),0,dp(10),0)
            background=NativeStyle.shape(activity,Color.WHITE,10)
            contentDescription="home.connection"
            setOnClickListener{action("home.upload")}
        }
        connectionCard.addView(connectionDot,lp(6,6));space(connectionCard,7)
        connectionCard.addView(connection,lp(0,-2,1f))
        footer.addView(connectionCard,lp(120,58));space(footer,18)

        val base=activity.getExternalFilesDir(null) ?: activity.filesDir
        val storage=runCatching{StatFs(base.absolutePath)}.getOrNull()
        val free=storage?.availableBytes ?: 0L
        val total=storage?.totalBytes ?: 0L
        val storageOkay=base.canWrite() && free>128L*1024*1024
        val strip=row().apply{
            background=NativeStyle.shape(activity,Color.rgb(248,251,255),9)
            contentDescription="home.device-status"
        }
        fun info(icon:String,title:String,value:TextView,check:View){
            val cell=row().apply{setPadding(dp(12),dp(10),dp(10),dp(10))}
            cell.addView(NativeStyle.icon(activity,icon),lp(16,18));space(cell,10)
            val words=col();words.addView(muted(title,10f));gap(words,6);words.addView(value)
            cell.addView(words,lp(0,-2,1f));space(cell,4);cell.addView(check,lp(14,14))
            strip.addView(cell,lp(0,-1,1f))
        }
        fun divider(){strip.addView(View(activity).apply{setBackgroundColor(NativeStyle.border)},lp(1,-1))}
        info("camera","相机",cameraName,cameraCheck);divider()
        info("screen","屏幕",text(String.format(Locale.ROOT,"%.2f × %.2f mm",state.settings.screenWidthMm,state.settings.screenHeightMm),11f,true),
            NativeStyle.icon(activity,"check",14,Color.rgb(5,169,126)));divider()
        info("storage","本地存储",text(if(storage!=null)String.format(Locale.ROOT,"可用 %.1f GB，共 %.1f GB",free/1073741824.0,total/1073741824.0) else "存储信息不可用",11f,true),
            NativeStyle.icon(activity,if(storageOkay)"check" else "alert",14,if(storageOkay)Color.rgb(5,169,126) else NativeStyle.danger))
        footer.addView(strip,lp(0,58,1f));body.addView(footer,lp(-1,58))
        addView(body,lp(-1,0,1f))
        updateTransfer(CaptureTransferClient.Snapshot())
    }

    private fun selected(block:(Int)->Unit)=object:AdapterView.OnItemSelectedListener{
        override fun onNothingSelected(parent:AdapterView<*>?){}
        override fun onItemSelected(parent:AdapterView<*>?,view:View?,position:Int,id:Long){block(position)}
    }
    private fun refreshReady(){
        val recognized=currentPerson.isNotBlank() && cameraAvailable
        cameraCheck.visibility=if(cameraAvailable)View.VISIBLE else View.INVISIBLE
        ready.text=if(currentPerson.isBlank())"请选择人员" else if(cameraAvailable)"相机已识别" else "请检查相机"
        ready.setTextColor(if(recognized)Color.rgb(12,119,90) else NativeStyle.blue)
        ready.background=NativeStyle.shape(activity,if(recognized)Color.rgb(229,247,239) else NativeStyle.lightBlue,6).apply{setStroke(0,0)}
    }
    fun updateCameras(options:List<CameraOption>){
        val chosen=if(state.settings.cameraId.isBlank())options.firstOrNull() else options.firstOrNull{it.id==state.settings.cameraId}
        cameraAvailable=chosen!=null
        cameraName.text=chosen?.label ?: "所选相机不可用"
        refreshReady()
    }
    fun updateTransfer(snapshot:CaptureTransferClient.Snapshot){
        val target=snapshot.targets.firstOrNull{it.id==snapshot.selectedTargetId}
        connection.text=if(target!=null)"采集端已连接" else "采集端未连接"
        connectionDot.background=GradientDrawable().apply{
            shape=GradientDrawable.OVAL
            setColor(if(target!=null)Color.rgb(23,181,143) else NativeStyle.muted)
        }
        connection.contentDescription=if(target==null)"采集端未连接处理端" else "采集端已连接 ${target.name}，${if(target.usb)"USB" else "局域网"}"
    }
}
