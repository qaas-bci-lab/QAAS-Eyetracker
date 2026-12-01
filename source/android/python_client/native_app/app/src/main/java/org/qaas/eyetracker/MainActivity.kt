package org.qaas.eyetracker

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.app.Dialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.BitmapFactory
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.provider.DocumentsContract
import android.text.InputType
import android.view.Gravity
import android.view.TextureView
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.view.WindowManager
import android.widget.*
import androidx.documentfile.provider.DocumentFile
import org.json.JSONObject
import java.io.File
import java.util.UUID
import java.util.concurrent.Executors

/** Platform controls own all navigation, dialogs and camera preview interactions. */
class MainActivity : Activity() {
    private lateinit var host: AppController
    private lateinit var repository: CaptureRepository
    private lateinit var state: CaptureState
    private lateinit var quietMode: CaptureQuietMode
    private var quietModePrompt: AlertDialog? = null
    private var experiment: ExperimentView? = null
    private var permissionAction: (() -> Unit)? = null
    private var folderAction: ((String) -> Unit)? = null
    private var imageAction: ((String) -> Unit)? = null
    private val dialogs = mutableSetOf<Dialog>()
    private val io = Executors.newSingleThreadExecutor()
    private var cameraBusy = false
    private var deletingRecords = false
    private var exportingRecords = false
    private var uploadingRecords = false
    private lateinit var transfer: CaptureTransferClient
    private var uploadDialog: CaptureUploadDialog? = null
    private var homeDashboard: CaptureDashboard? = null
    private var destroying = false
    private class InvalidForm : RuntimeException()
    private data class Panel(val dialog: Dialog, val body: LinearLayout, val footer: LinearLayout, val toolbar: LinearLayout)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        quietMode=CaptureQuietMode(this)
        runCatching{quietMode.leave()}
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        host = AppController(this)
        transfer = CaptureTransferClient(this)
        transfer.start { snapshot -> uploadDialog?.update(snapshot);homeDashboard?.updateTransfer(snapshot) }
        repository = CaptureRepository(this)
        safe { state = repository.load(); showHome() }
        if (!::state.isInitialized) {
            val body = column(24).apply { gravity = Gravity.CENTER }
            body.addView(label("配置暂时无法读取", 24f, true))
            body.addView(label("原配置和采集文件会保留，请重试或复制错误详情。"))
            body.addView(button("重新读取", "recovery.retry", true) { state = repository.load(); showHome() }, lp(-1, 52))
            setContentView(body)
        }
        window.decorView.post { ui { if(::state.isInitialized)requestQuietModeAccess() } }
    }
    private fun dp(value: Int) = NativeStyle.dp(this, value)
    private fun lp(w: Int = -1, h: Int = -2, weight: Float = 0f) = LinearLayout.LayoutParams(if(w<0)w else dp(w), if(h<0)h else dp(h), weight)
    private fun label(value: String, size: Float = 16f, bold: Boolean = false) = NativeStyle.text(this, value, size, bold)
    private fun column(padding: Int = 0) = NativeStyle.column(this, padding)
    private fun row() = NativeStyle.row(this)
    private fun gap(parent: LinearLayout, size: Int = 12) { parent.addView(NativeStyle.gap(this, true, size)) }
    private fun space(parent: LinearLayout, size: Int = 12) { parent.addView(NativeStyle.gap(this, false, size)) }
    private fun button(caption: String, key: String = caption, primary: Boolean = false, action: () -> Unit) = NativeStyle.button(this, caption, primary).apply {
        contentDescription = key
        setOnClickListener { safe(action) }
    }
    private fun input(value: String, key: String, numeric: Boolean = false) = NativeStyle.input(this, value).apply {
        contentDescription = key
        if (numeric) inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
    }
    private fun select(values: List<String>, key: String, position: Int = 0) = NativeStyle.spinner(this,values,position).apply {
        contentDescription = key
    }
    private fun field(parent: LinearLayout, caption: String, view: View) {
        if(view.id == View.NO_ID)view.id=View.generateViewId()
        parent.addView(label(caption,15f).apply { labelFor=view.id;setTextColor(NativeStyle.muted) }, lp(-1,28))
        parent.addView(view,lp(-1,48));gap(parent)
    }
    private fun fieldPair(parent:LinearLayout,a:String,av:View,b:String,bv:View){
        if(resources.configuration.screenWidthDp<600){field(parent,a,av);field(parent,b,bv);return}
        val line=row();val left=column();val right=column()
        field(left,a,av);field(right,b,bv)
        line.addView(left,lp(0,-2,1f));space(line,16);line.addView(right,lp(0,-2,1f));parent.addView(line)
    }
    private fun safe(action: () -> Unit) { try { action() } catch (_: InvalidForm) { } catch (error: Exception) { showError(error) } }
    private fun ui(action: () -> Unit) = runOnUiThread { if(!destroying && !isDestroyed && !isFinishing)safe(action) }
    private fun toast(message: String) { Toast.makeText(this,message,Toast.LENGTH_LONG).show() }
    private fun showError(error: Throwable) {
        if(destroying || isDestroyed || isFinishing)return
        val report=error.stackTraceToString()
        runCatching { File(filesDir,"last-native-error.txt").writeText(report) }
        AlertDialog.Builder(this).setTitle("未能完成操作").setMessage(error.message ?: "请重试")
            .setPositiveButton("知道了",null).setNeutralButton("复制详情"){_,_->
                (getSystemService(CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("QAAS",report));toast("详情已复制")
            }.show()
    }
    private fun commit(action: () -> Unit) {
        val original=state.toJson()
        try { action();repository.save(state) } catch(error:Exception) { state=CaptureState.fromJson(original);throw error }
    }
    private fun panel(title: String, widthDp: Int = 860, heightDp: Int = 680, dismissed: (() -> Unit)? = null): Panel {
        val dialog=Dialog(this).apply { requestWindowFeature(Window.FEATURE_NO_TITLE) }
        val card=column().apply { background=NativeStyle.shape(this@MainActivity,Color.WHITE,16);clipToOutline=true }
        val header=row().apply{setPadding(dp(22),dp(10),dp(22),dp(10))}
        val heading=column();heading.addView(label(title,22f,true))
        val subtitle=when(title){"历史记录"->"查看、导出已完成的实验与测试记录";"设置"->"采集设备、屏幕参数与数据导出";else->""}
        if(subtitle.isNotEmpty()){gap(heading,4);heading.addView(label(subtitle,11f).apply{setTextColor(NativeStyle.muted)})}
        header.addView(heading,lp(0,-2,1f));header.addView(NativeStyle.closeButton(this){dialog.dismiss()},lp(36,36))
        card.addView(header,lp(-1,72));card.addView(NativeStyle.divider(this))
        val content=column().apply{setPadding(dp(22),dp(16),dp(10),dp(12))}
        val toolbar=column().apply{setPadding(0,0,dp(12),0)};content.addView(toolbar)
        val body=column();val scroll=NativeStyle.scroll(this,body)
        content.addView(scroll,lp(-1,0,1f));card.addView(content,lp(-1,0,1f));card.addView(NativeStyle.divider(this))
        val footer=row().apply { gravity=Gravity.END;setPadding(dp(22),dp(12),dp(22),dp(12));setBackgroundColor(Color.rgb(248,251,255)) }
        footer.addView(button("取消","action.cancel"){dialog.dismiss()},lp(80,38));card.addView(footer,lp(-1,62))
        dialog.setContentView(card);dialogs.add(dialog)
        dialog.setOnDismissListener { dialogs.remove(dialog);dismissed?.invoke() }
        dialog.show();dialog.window?.setBackgroundDrawableResource(android.R.color.transparent)
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        dialog.window?.setDimAmount(.58f)
        val display=resources.displayMetrics
        val referenceTablet=resources.configuration.screenWidthDp>=900
        val width=if(referenceTablet && title=="历史记录")(display.widthPixels*.84f).toInt() else if(referenceTablet && title=="设置")(display.widthPixels*.76f).toInt() else minOf(display.widthPixels-dp(2*NativeStyle.screenGutter(this)),dp(widthDp))
        val height=if(referenceTablet && title in listOf("历史记录","设置"))(display.heightPixels*.86f).toInt() else dp(heightDp)
        dialog.window?.setLayout(width,minOf(height,(display.heightPixels-dp(48)).coerceAtLeast(dp(240))))
        return Panel(dialog,body,footer,toolbar)
    }
    private fun action(panel: Panel, caption: String, key: String, primary: Boolean = false, handler: () -> Unit) {
        space(panel.footer);panel.footer.addView(button(caption,key,primary,handler),lp(if(caption.length>4)132 else 96,38))
    }
    private fun invalid(field: EditText, message: String): Nothing { field.error=message;field.requestFocus();throw InvalidForm() }
    private fun number(field: EditText, minimum: Double, maximum: Double): Double {
        val value=field.text.toString().trim().toDoubleOrNull()
        if(value==null || !value.isFinite() || value<minimum || value>maximum)invalid(field,"请输入 $minimum 至 $maximum 的有效数字")
        return value
    }
    private fun section(body:LinearLayout,title:String){
        if(body.childCount>0){gap(body,12);body.addView(NativeStyle.divider(this));gap(body,8)}
        val heading=row()
        val symbol=when(title){"相机"->"camera";"屏幕参数"->"screen";"数据与导出"->"storage";"开始方式"->"play";else->"network"}
        heading.addView(NativeStyle.icon(this,symbol,18),lp(18,18));space(heading,8)
        heading.addView(label(title,17f,true),lp(-2,26))
        if(title=="开始方式"){
            space(heading,12);heading.addView(label("校准后开始录制",13f).apply{setTextColor(NativeStyle.muted)},lp(-2,26))
        }
        body.addView(heading,lp(-1,26));gap(body,4)
    }

    private fun showHome() {
        window.decorView.systemUiVisibility=View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
        val dashboard=CaptureDashboard(this,state,{key->safe{
            when(key){
                "home.history"->showHistory()
                "home.upload"->showUpload()
                "home.settings"->showSettings()
                "nav.experiment","nav.test"->{commit{state.mode=key.substringAfter('.')};showHome()}
                "home.add-person"->editPerson()
                "home.people"->managePeople()
                "home.edit-scheme"->editScheme(state.schemeForMode())
                "home.schemes"->manageSchemes()
                "home.start"->begin()
            }
        }},{id->safe{if(id!=state.selectedParticipantId)commit{state.selectedParticipantId=id}}},
            {id->safe{if(id!=state.selectedSchemeIds[state.mode])commit{state.selectedSchemeIds[state.mode]=id}}})
        homeDashboard=dashboard;setContentView(dashboard)
        dashboard.updateTransfer(transfer.currentSnapshot)
        if(checkSelfPermission(Manifest.permission.CAMERA)==PackageManager.PERMISSION_GRANTED)
            host.listCameras{result->ui{if(homeDashboard===dashboard)dashboard.updateCameras(result.getOrDefault(emptyList()))}}
        else dashboard.updateCameras(emptyList())
    }
    private fun listener(action:(Int)->Unit)=object:AdapterView.OnItemSelectedListener{
        override fun onNothingSelected(parent:AdapterView<*>?){}
        override fun onItemSelected(parent:AdapterView<*>?,view:View?,position:Int,id:Long){safe{action(position)}}
    }
    private fun editPerson(existing:CaptureParticipant?=null) {
        val compactWide=resources.configuration.screenWidthDp>=600
        val form=panel(if(existing==null)"新增人员" else "编辑人员",640,if(compactWide)370 else 540)
        val name=input(existing?.name ?: "","person.name");val id=input(existing?.id ?: "","person.id")
        val age=input(existing?.age?.toString() ?: "","person.age",true).apply{inputType=InputType.TYPE_CLASS_NUMBER}
        var selectedSex=existing?.sex ?: ""
        val sex=row();val sexButtons=mutableListOf<Pair<String,Button>>()
        fun refreshSex(){sexButtons.forEach{(value,view)->
            val selected=selectedSex==value;view.isSelected=selected
            view.setTextColor(if(selected)Color.WHITE else NativeStyle.ink)
            view.background=android.graphics.drawable.RippleDrawable(ColorStateList.valueOf(Color.argb(38,29,98,207)),NativeStyle.shape(this,if(selected)NativeStyle.blue else NativeStyle.surface,12),null)
        }}
        listOf("男" to "male","女" to "female").forEachIndexed{index,(value,key)->
            if(index>0)space(sex,8)
            val choice=button(value,"person.sex.$key"){selectedSex=if(selectedSex==value)"" else value;refreshSex()}
            sexButtons.add(value to choice);sex.addView(choice,lp(0,48,1f))
        };refreshSex()
        fieldPair(form.body,"编号",id,"姓名（选填）",name);fieldPair(form.body,"年龄（选填）",age,"性别（选填）",sex)
        action(form,"保存","person.save",true){
            val n=name.text.toString().trim();val code=id.text.toString().trim();val ageText=age.text.toString().trim();val years=ageText.toIntOrNull()
            if(code.isEmpty() || code.any{it.code<32 || it in "<>:\"/\\|?*"})invalid(id,"请填写有效编号，勿使用文件名保留字符")
            if(state.people.any{it.id==code && it.id!=existing?.id})invalid(id,"该编号已存在")
            if(ageText.isNotEmpty() && (years==null || years !in 0..120))invalid(age,"请填写0至120的整数")
            val data=existing?.toJson() ?: JSONObject();data.put("name",n).put("participant_id",code).put("age",years ?: JSONObject.NULL).put("sex",selectedSex)
            if(existing==null)data.put("person_key",UUID.randomUUID().toString())
            val value=CaptureParticipant.fromJson(data);value.validate()
            commit{val index=state.people.indexOfFirst{it.id==existing?.id};if(index<0)state.people.add(value) else state.people[index]=value;state.selectedParticipantId=code}
            form.dialog.dismiss();showHome()
        }
    }
    private fun managePeople() {
        val form=panel("人员管理")
        if(state.people.isEmpty())form.body.addView(label("暂无人员，请先新增。"))
        state.people.toList().forEach{person->
            val line=row();line.addView(label(if(person.name.isBlank())person.id else "${person.name}  ${person.id}"),lp(0,48,1f))
            line.addView(button("编辑","person.edit.${person.id}"){form.dialog.dismiss();editPerson(person)},lp(88,48));space(line)
            line.addView(button("删除","person.delete.${person.id}"){
                choosePersonDeletion(person,form.dialog)
            }.apply{NativeStyle.styleActionButton(this,destructive=true)},lp(88,48));form.body.addView(line);gap(form.body)
        }
        action(form,"新增","people.add",true){form.dialog.dismiss();editPerson()}
    }
    private fun removePerson(person:CaptureParticipant,manager:Dialog){
        commit{
            val index=state.people.indexOfFirst{it.id==person.id && it.personKey==person.personKey}
            check(index>=0){"人员信息已变化，请刷新后重试"}
            state.people.removeAt(index)
            if(state.selectedParticipantId==person.id && state.people.none{it.id==person.id})state.selectedParticipantId=""
        }
        manager.dismiss();showHome()
    }
    private fun choosePersonDeletion(person:CaptureParticipant,manager:Dialog){
        if(exportingRecords || uploadingRecords){toast("正在导出记录，请稍候");return}
        if(deletingRecords){toast("正在删除记录，请稍候");return}
        val choices=column(20)
        val choice=AlertDialog.Builder(this).setTitle("删除人员：${person.id}")
            .setView(choices).setNegativeButton("取消",null).create()
        choices.addView(button("仅删除人员，保留记录","person.delete.profile-only"){
            choice.dismiss();removePerson(person,manager)
        }.apply{NativeStyle.styleActionButton(this)},lp(-1,-2))
        gap(choices,12)
        choices.addView(button("删除人员及记录","person.delete.with-records"){
            choice.dismiss();planPersonRecordDeletion(person,manager)
        }.apply{NativeStyle.styleActionButton(this,destructive=true)},lp(-1,-2))
        dialogs.add(choice);choice.setOnDismissListener{dialogs.remove(choice)};choice.show()
        choice.getButton(AlertDialog.BUTTON_NEGATIVE).contentDescription="person.delete.cancel"
        styleDeletionDialog(choice)
    }
    private fun styleDeletionDialog(dialog:AlertDialog){
        dialog.window?.setBackgroundDrawable(NativeStyle.shape(this))
        listOf(AlertDialog.BUTTON_NEGATIVE,AlertDialog.BUTTON_POSITIVE).forEach{which->
            dialog.getButton(which)?.takeIf{it.visibility==View.VISIBLE}?.apply{
                NativeStyle.styleActionButton(this,destructive=which==AlertDialog.BUTTON_POSITIVE,filled=which==AlertDialog.BUTTON_POSITIVE)
                (layoutParams as? ViewGroup.MarginLayoutParams)?.let{params->
                    // The platform button panel reserves its own vertical space.
                    // Extra vertical margins clip the 48dp touch surface on API 30.
                    params.marginStart=dp(8);params.marginEnd=dp(8);params.topMargin=0;params.bottomMargin=0
                    layoutParams=params
                }
            }
        }
        // Reserve spacing in the panel itself, so AlertDialog measures it too.
        (dialog.getButton(AlertDialog.BUTTON_NEGATIVE).parent as? ViewGroup)?.apply{
            setPadding(paddingLeft,dp(12),paddingRight,dp(12))
            minimumHeight=dp(72)
            layoutParams=layoutParams.apply{height=ViewGroup.LayoutParams.WRAP_CONTENT}
        }
    }
    private fun planPersonRecordDeletion(person:CaptureParticipant,manager:Dialog){
        if(cameraBusy || experiment!=null || deletingRecords || exportingRecords || uploadingRecords){toast("请等待当前操作完成后再删除记录");return}
        val deletion=ParticipantRecordDeletion(this)
        var cancelled=false
        val scanning=AlertDialog.Builder(this).setTitle("正在查找记录")
            .setView(ProgressBar(this).apply{setPadding(dp(24),dp(24),dp(24),dp(24))})
            .setNegativeButton("取消"){_,_->cancelled=true}.create()
        scanning.setOnCancelListener{cancelled=true}
        dialogs.add(scanning);scanning.setOnDismissListener{dialogs.remove(scanning)};scanning.show()
        io.execute{
            // ZIP destinations hold independent copies, not an active capture root.
            val result=runCatching{deletion.plan(person,"")}
            ui{
                scanning.dismiss()
                if(!cancelled)result.fold(onSuccess={plan->
                    val warning=AlertDialog.Builder(this).setTitle("永久删除人员及记录？")
                        .setMessage("人员：${person.id}\n本机记录：${plan.localCount} 份\n共享记录：${plan.sharedCount} 份\n\n这些记录删除后无法恢复。\n已导出的 ZIP 副本会保留。")
                        .setNegativeButton("取消",null).setPositiveButton("永久删除"){_,_->
                            safe{deletePersonRecords(person,manager,deletion,plan)}
                        }.create()
                    dialogs.add(warning);warning.setOnDismissListener{dialogs.remove(warning)};warning.show()
                    warning.getButton(AlertDialog.BUTTON_POSITIVE).contentDescription="person.records.confirm-delete"
                    warning.getButton(AlertDialog.BUTTON_NEGATIVE).contentDescription="person.records.cancel-delete"
                    styleDeletionDialog(warning)
                },onFailure={showError(IllegalStateException("尚未开始删除记录。${it.message ?: "请检查保存位置后重试"}",it))})
            }
        }
    }
    private fun deletePersonRecords(person:CaptureParticipant,manager:Dialog,deletion:ParticipantRecordDeletion,plan:ParticipantRecordDeletion.Plan){
        if(cameraBusy || experiment!=null || deletingRecords || exportingRecords || uploadingRecords){toast("请等待当前操作完成后再删除记录");return}
        deletingRecords=true
        val progress=AlertDialog.Builder(this).setTitle("正在删除记录")
            .setView(ProgressBar(this).apply{setPadding(dp(24),dp(24),dp(24),dp(24))}).setCancelable(false).create()
        dialogs.add(progress);progress.setOnDismissListener{dialogs.remove(progress)};progress.show()
        io.execute{
            val result=runCatching{deletion.delete(plan)}
            ui{
                deletingRecords=false;progress.dismiss()
                result.fold(onSuccess={
                    try{removePerson(person,manager);toast("人员及记录已删除")}
                    catch(cause:Exception){showError(IllegalStateException("记录已删除，人员配置尚未删除，请重试。",cause))}
                },onFailure={showError(IllegalStateException("人员配置已保留。\n${it.message ?: "记录删除未完成，请检查后重试。"}",it))})
            }
        }
    }
    private fun manageSchemes() {
        val mode=state.mode;val form=panel(if(mode=="test")"测试方案管理" else "实验方案管理")
        state.schemesForMode(mode).toList().forEach{scheme->
            val line=row();line.addView(label(scheme.displayName(mode)),lp(0,48,1f))
            line.addView(button("编辑","scheme.edit.${scheme.id}"){form.dialog.dismiss();editScheme(scheme)},lp(88,48));space(line)
            line.addView(button("复制","scheme.copy.${scheme.id}"){
                val copy=CaptureScheme.fromJson(scheme.toJson(),mode);copy.id=UUID.randomUUID().toString();copy.name=uniqueName("${scheme.name} 副本",mode)
                if(mode=="test"){val seed=SchemeDefaults.nextTestSeed(state.testSchemes);copy.randomSeed=seed.toLong();copy.unsignedSeedDecimal=seed}
                form.dialog.dismiss();editScheme(copy,true)
            },lp(88,48));space(line)
            line.addView(button("删除","scheme.delete.${scheme.id}"){
                val warning=AlertDialog.Builder(this).setTitle("删除方案配置？").setMessage(scheme.name).setNegativeButton("取消",null)
                    .setPositiveButton("删除"){_,_->safe{commit{state.schemesForMode(mode).removeAll{it.id==scheme.id};state.selectedSchemeIds[mode]=state.schemesForMode(mode).first().id};form.dialog.dismiss();showHome()}}.create()
                dialogs.add(warning);warning.setOnDismissListener{dialogs.remove(warning)};warning.show()
                warning.getButton(AlertDialog.BUTTON_POSITIVE).contentDescription="scheme.delete.confirm"
                warning.getButton(AlertDialog.BUTTON_NEGATIVE).contentDescription="scheme.delete.cancel"
                styleDeletionDialog(warning)
            }.apply{isEnabled=state.schemesForMode(mode).size>1;NativeStyle.styleActionButton(this,destructive=true)},lp(88,48));form.body.addView(line);gap(form.body)
        }
        action(form,"新建","scheme.new",true){
            val value=if(mode=="test")SchemeDefaults.testVariant(SchemeDefaults.nextTestSeed(state.testSchemes)) else CaptureScheme.factory(mode)
            value.id=UUID.randomUUID().toString();value.name=uniqueName("新方案",mode);form.dialog.dismiss();editScheme(value,true)
        }
        if(mode=="test")action(form,"新增种子方案","scheme.new-seed"){addTestSeedVariant(form.dialog)}
    }
    private fun addTestSeedVariant(manager:Dialog){
        val form=panel("新增默认测试种子方案",560,300)
        val seed=input(SchemeDefaults.nextTestSeed(state.testSchemes),"scheme.variant.seed",true).apply{
            inputType=InputType.TYPE_CLASS_NUMBER
        }
        form.body.addView(label("随机种子（1–9999）",16f,true));gap(form.body,8)
        form.body.addView(seed,lp(-1,52))
        action(form,"下一步","scheme.variant.create",true){
            val number=seed.text.toString().trim().toIntOrNull()
            if(number==null || number !in 1..9999)invalid(seed,"请输入1–9999的整数")
            val decimal=number!!.toString()
            if(state.testSchemes.any{it.seedNumber().toString()==decimal})invalid(seed,"该随机种子已有方案，请换一个数字")
            val draft=SchemeDefaults.testVariant(decimal)
            form.dialog.dismiss();manager.dismiss();editScheme(draft,true)
        }
    }
    private fun uniqueName(base:String,mode:String):String{var name=base;var n=2;while(state.schemesForMode(mode).any{it.name==name})name="$base ${n++}";return name}
    private fun editScheme(original:CaptureScheme,isNew:Boolean=false){
        val mode=state.mode
        SchemeEditor(this,mode,original,{callback->imageAction=callback;val intent=Intent(Intent.ACTION_OPEN_DOCUMENT).apply{type="image/*";addCategory(Intent.CATEGORY_OPENABLE);addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)};try{startActivityForResult(intent,63)}catch(error:Exception){imageAction=null;throw error}}){draft->
            if(state.schemesForMode(mode).any{it.id!=draft.id && it.displayName(mode)==draft.displayName(mode)})
                throw IllegalArgumentException(if(mode=="test")"相同名称和随机种子的方案已存在" else "该方案名称已存在")
            commit{val values=state.schemesForMode(mode);val index=if(isNew)-1 else values.indexOfFirst{it.id==draft.id};if(index<0)values.add(draft) else values[index]=draft;state.selectedSchemeIds[mode]=draft.id};showHome()
        }.show()
    }
    private fun showSettings() {
        if(exportingRecords || uploadingRecords){toast("正在导出记录，请稍候");return}
        if(deletingRecords){toast("正在删除记录，请稍候");return}
        if(cameraBusy){toast("正在关闭相机预览，请稍候");return}
        var draft=CaptureSettings.fromJson(state.settings.toJson());var opened=false;var dismissed=false
        var switching=false;var discovering=false;var closing=false
        fun closePreview(){
            if(!opened || switching || closing || destroying)return
            closing=true;cameraBusy=true
            host.closeSession("preview_closed"){result->ui{
                cameraBusy=false;if(result.isFailure)showError(result.exceptionOrNull()!!);showHome()
            }}
        }
        val form=panel("设置",920,760){
            dismissed=true;host.bindPreview(null)
            if(opened && experiment==null && !destroying){cameraBusy=true;closePreview()}
        }
        section(form.body,"相机")
        val status=label("正在检测相机",13f).apply{contentDescription="settings.camera-status";setTextColor(NativeStyle.muted)}
        val statusDot=View(this).apply{
            background=android.graphics.drawable.GradientDrawable().apply{shape=android.graphics.drawable.GradientDrawable.OVAL;setColor(Color.rgb(35,174,139))}
            visibility=View.GONE;importantForAccessibility=View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }
        fun cameraStatus(value:String,healthy:Boolean=false){
            status.text=value;status.visibility=if(value.isBlank())View.GONE else View.VISIBLE
            statusDot.visibility=if(healthy && value.isNotBlank())View.VISIBLE else View.GONE
        }
        val slots=row();val cameraSlot=column();val fpsSlot=column()
        val cameraColumn=column().apply{addView(label("采集设备",13f).apply{setTextColor(NativeStyle.muted)},lp(-1,20));addView(cameraSlot)}
        val fpsColumn=column().apply{addView(label("采样率",13f).apply{setTextColor(NativeStyle.muted)},lp(-1,20));addView(fpsSlot)}
        slots.addView(cameraColumn,lp(0,-2,2f));space(slots,12);slots.addView(fpsColumn,lp(0,-2,1f));form.body.addView(slots);gap(form.body,12)
        var options:List<CameraOption> = emptyList();var chosen=0;var selectedRate=draft.cameraFps;var rateSelector:Spinner?=null;var cameraSelector:Spinner?=null
        var activeCamera:Pair<String,Int>?=null
        val preview=TextureView(this).apply{contentDescription="settings.camera-preview";visibility=View.GONE;isOpaque=false}
        val previewFrame=FrameLayout(this).apply{
            background=NativeStyle.shape(this@MainActivity,Color.rgb(15,28,48),10).apply{setStroke(0,Color.TRANSPARENT)}
            outlineProvider=android.view.ViewOutlineProvider.BACKGROUND;clipToOutline=true
            addView(preview,FrameLayout.LayoutParams(-1,-1))
        }
        form.body.addView(previewFrame,lp(-1,188));gap(form.body,6)
        fun openPreview(){
            if(dismissed || switching || discovering)return
            val option=options.getOrNull(chosen) ?: return
            val requested=option.id to selectedRate
            if(activeCamera==requested){cameraStatus("相机预览已连接",true);return}
            switching=true;opened=true;preview.visibility=View.VISIBLE;host.bindPreview(preview);cameraStatus("正在连接相机")
            host.applyCamera(requested.first,requested.second){result->ui{
                switching=false
                if(dismissed)closePreview() else{
                    result.fold(onSuccess={
                        activeCamera=requested;draft.cameraId=requested.first;draft.cameraFps=requested.second
                        host.setPreviewTransform(0,false,true);cameraStatus("相机预览已连接",true)
                    },onFailure={activeCamera=null;preview.visibility=View.GONE;cameraStatus(it.message ?: "打开失败")})
                    val latest=options.getOrNull(chosen)?.id to selectedRate
                    if(latest!=requested)openPreview()
                }
            }}
        }
        fun rates(index:Int){
            chosen=index;fpsSlot.removeAllViews()
            val values=options.getOrNull(index)?.supportedFps.orEmpty().ifEmpty{listOf(30)}
            val initial=values.indexOf(selectedRate).takeIf{it>=0} ?: values.indexOf(30).coerceAtLeast(0)
            selectedRate=values[initial]
            val selector=select(values.map{"$it Hz"},"settings.fps",initial);rateSelector=selector
            fpsSlot.addView(selector,lp(-1,38))
            selector.onItemSelectedListener=listener{position->
                if(rateSelector===selector && values.getOrNull(position)!=null && selectedRate!=values[position]){
                    selectedRate=values[position];openPreview()
                }
            }
        }
        fun discoverCameras(){
            if(dismissed || discovering || switching)return
            cameraPermission{
                if(!dismissed && !discovering && !switching){
                    discovering=true;cameraStatus("正在检测相机")
                    host.listCameras{result->ui{
                        discovering=false
                        if(!dismissed)result.fold(onSuccess={values->
                            options=values;activeCamera=null;cameraSelector=null;rateSelector=null;cameraSlot.removeAllViews();fpsSlot.removeAllViews()
                            if(values.isEmpty()){
                                activeCamera=null;preview.visibility=View.GONE;host.bindPreview(null);cameraStatus("未找到可用相机")
                            } else{
                                val initial=values.indexOfFirst{it.id==draft.cameraId}.coerceAtLeast(0)
                                val cameras=select(values.map{it.label},"settings.camera",initial);cameraSelector=cameras
                                cameraSlot.addView(cameras,lp(-1,38));rates(initial)
                                cameras.onItemSelectedListener=listener{position->if(cameraSelector===cameras && position!=chosen && position in options.indices){rates(position);openPreview()}}
                                openPreview()
                            }
                        },onFailure={cameraStatus(it.message ?: "查找失败")})
                    }}
                }
            }
        }
        val controls=row()
        controls.addView(statusDot,lp(6,6));space(controls,6);controls.addView(status,lp(0,32,1f));space(controls,12)
        controls.addView(button("重新检测","settings.find-camera"){discoverCameras()}.apply{
            NativeStyle.decorateButton(this,"refresh","outline");textSize=13f
        },lp(116,32));form.body.addView(controls)
        section(form.body,"屏幕参数")
        fun screenPair(captionA:String,a:View,captionB:String,b:View){
            val line=row();val left=column();val right=column()
            if(a.id==View.NO_ID)a.id=View.generateViewId();if(b.id==View.NO_ID)b.id=View.generateViewId()
            left.addView(label(captionA,13f).apply{setTextColor(NativeStyle.muted);labelFor=a.id},lp(-1,20));left.addView(a,lp(-1,38))
            right.addView(label(captionB,13f).apply{setTextColor(NativeStyle.muted);labelFor=b.id},lp(-1,20));right.addView(b,lp(-1,38))
            line.addView(left,lp(0,-2,2f));space(line,12);line.addView(right,lp(0,-2,1f))
            form.body.addView(line);gap(form.body,8)
        }
        val widthMm=input(draft.screenWidthMm.toString(),"settings.width-mm",true)
        val heightMm=input(draft.screenHeightMm.toString(),"settings.height-mm",true)
        screenPair("屏幕宽度（毫米）",widthMm,"屏幕高度（毫米）",heightMm)
        val widthPx=input(draft.screenWidthPx.toString(),"settings.width-px",true)
        val heightPx=input(draft.screenHeightPx.toString(),"settings.height-px",true)
        screenPair("分辨率宽度（像素）",widthPx,"分辨率高度（像素）",heightPx)
        form.body.addView(button("使用当前分辨率","settings.current-resolution"){
            val metrics=android.util.DisplayMetrics();windowManager.defaultDisplay.getRealMetrics(metrics)
            widthPx.setText(metrics.widthPixels.toString());heightPx.setText(metrics.heightPixels.toString())
        }.apply{NativeStyle.decorateButton(this,"screen","soft")},lp(-1,40))
        section(form.body,"数据与导出")
        form.body.addView(label("采集数据目录",13f).apply{setTextColor(NativeStyle.muted)},lp(-1,20))
        form.body.addView(label(File(getExternalFilesDir(null) ?: filesDir,"QAAS-Eyetracker").absolutePath,14f,true).apply{setTextIsSelectable(true)},lp(-1,-2));gap(form.body,12)
        form.body.addView(label("ZIP 导出目录",13f).apply{setTextColor(NativeStyle.muted)},lp(-1,20))
        val folder=label(exportFolderLabel(draft.storageRoot),14f).apply{setTextIsSelectable(true)};form.body.addView(folder);gap(form.body,12)
        form.body.addView(button("选择导出目录","settings.choose-folder"){
            pickFolder(draft.storageRoot){uri->if(!dismissed){draft.storageRoot=uri;folder.text=exportFolderLabel(uri)}}
        }.apply{NativeStyle.decorateButton(this,"folder","soft")},lp(-1,40))
        section(form.body,"开始方式")
        val start=select(listOf("点击开始按钮","触摸任意位置（含鼠标）"),"settings.start-mode",if(draft.startControl=="touch")1 else 0)
        form.body.addView(label("开始方式",13f).apply{setTextColor(NativeStyle.muted)},lp(-1,20));form.body.addView(start,lp(-1,38))
        section(form.body,"同步标记")
        val lsl=CheckBox(this).apply{text="启用局域网 LSL 标记";textSize=15f;minHeight=dp(38);setTextColor(NativeStyle.ink);buttonTintList=ColorStateList.valueOf(NativeStyle.blue);contentDescription="settings.lsl";isChecked=draft.lslEnabled};form.body.addView(lsl)
        form.footer.addView(button("恢复默认","settings.reset-defaults"){
            if(switching || discovering){toast("相机连接中，请稍候");throw InvalidForm()}
            val confirmation=AlertDialog.Builder(this).setTitle("恢复默认设置？")
                .setMessage("相机、屏幕参数、开始方式、同步和 ZIP 导出目录将恢复默认。点击保存后生效；人员、方案及采集数据会保留。")
                .setNegativeButton("取消",null).setPositiveButton("恢复默认"){_,_->safe{
                    if(!dismissed){
                        if(switching || discovering){toast("相机连接中，请稍候");throw InvalidForm()}
                        draft=CaptureSettings()
                        widthMm.setText(draft.screenWidthMm.toString());heightMm.setText(draft.screenHeightMm.toString())
                        widthPx.setText(draft.screenWidthPx.toString());heightPx.setText(draft.screenHeightPx.toString())
                        start.setSelection(0,false);lsl.isChecked=draft.lslEnabled
                        folder.text=exportFolderLabel(draft.storageRoot)
                        selectedRate=draft.cameraFps
                        discoverCameras()
                    }
                }}.create()
            dialogs.add(confirmation);confirmation.setOnDismissListener{dialogs.remove(confirmation)};confirmation.show()
            confirmation.getButton(AlertDialog.BUTTON_POSITIVE).contentDescription="settings.reset-confirm"
        }.apply{NativeStyle.decorateButton(this,"refresh","outline")},0,lp(112,38))
        form.footer.addView(View(this),1,lp(0,1,1f))
        action(form,"保存","settings.save",true){
            if(switching || discovering){toast("相机连接中，请稍候");throw InvalidForm()}
            val selectedCamera=options.getOrNull(chosen)
            if(selectedCamera!=null && activeCamera!=(selectedCamera.id to selectedRate)){
                toast("所选相机尚未连接成功，请重新检测后保存");throw InvalidForm()
            }
            draft.screenWidthMm=number(widthMm,1.0,10000.0);draft.screenHeightMm=number(heightMm,1.0,10000.0);draft.screenWidthPx=number(widthPx,1.0,32768.0).toInt();draft.screenHeightPx=number(heightPx,1.0,32768.0).toInt()
            draft.startControl=if(start.selectedItemPosition==0)"button" else "touch";draft.lslEnabled=lsl.isChecked;draft.validate()
            commit{state.settings=draft}
            form.dialog.dismiss();showHome()
        }
        (form.footer.getChildAt(form.footer.childCount-1) as? Button)?.let{NativeStyle.decorateButton(it,"check","primary")}
        form.body.post{discoverCameras()}
    }
    private fun cameraPermission(action:()->Unit){
        if(checkSelfPermission(Manifest.permission.CAMERA)==PackageManager.PERMISSION_GRANTED){action();return}
        if(permissionAction!=null){toast("正在等待相机授权");return}
        permissionAction=action;requestPermissions(arrayOf(Manifest.permission.CAMERA),41)
    }
    private fun pickFolder(initialUri:String="",callback:(String)->Unit){
        if(folderAction!=null){toast("请先完成当前文件夹选择");return};folderAction=callback
        val intent=Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).apply{
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION)
            if(initialUri.startsWith("content://"))putExtra(DocumentsContract.EXTRA_INITIAL_URI,Uri.parse(initialUri))
        }
        try{startActivityForResult(intent,62)}catch(error:Exception){folderAction=null;throw error}
    }
    private fun storageValid(raw:String):Boolean=runCatching{
        if(!raw.startsWith("content://"))return@runCatching false
        val uri=Uri.parse(raw);val grant=contentResolver.persistedUriPermissions.any{it.uri==uri && it.isReadPermission && it.isWritePermission}
        val folder=DocumentFile.fromTreeUri(this,uri);grant && folder!=null && folder.isDirectory && folder.canRead() && folder.canWrite()
    }.getOrDefault(false)
    private fun requestQuietModeAccess(){
        if(quietMode.granted || quietModePrompt?.isShowing==true)return
        val dialog=AlertDialog.Builder(this).setTitle("允许采集免打扰")
            .setMessage("程序在前台时会自动开启免打扰，切到其他应用后恢复。请先在系统设置中允许 QAAS-Eyetracker 访问免打扰。")
            .setNegativeButton("稍后",null).setPositiveButton("去授权"){_,_->safe{
                startActivityForResult(Intent(android.provider.Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS),64)
            }}.create()
        quietModePrompt=dialog;dialogs.add(dialog)
        dialog.setOnDismissListener{dialogs.remove(dialog);quietModePrompt=null}
        dialog.show()
    }
    private fun begin(){
        if(deletingRecords){toast("正在删除记录，请稍候");return}
        if(exportingRecords || uploadingRecords){toast("正在导出记录，请稍候");return}
        if(cameraBusy){toast("正在关闭相机预览，请稍候");return};if(experiment!=null)return
        val person=state.people.firstOrNull{it.id==state.selectedParticipantId}
        if(person==null){toast("请先选择人员");return}
        person.validate()
        if(!quietMode.granted){
            requestQuietModeAccess()
            return
        }
        cameraPermission{
            val scheme=CaptureScheme.fromJson(state.schemeForMode().toJson(),state.mode);scheme.validate()
            val settings=CaptureSettings.fromJson(state.settings.toJson());settings.validate();host.bindPreview(null)
            val view=ExperimentView(this,host,person,scheme,settings,state.mode=="test"){message->
                if(destroying || isDestroyed || isFinishing)host.release() else ui{experiment?.dispose();experiment=null;showHome();if(message.isNotBlank())toast(message)}
            }
            try{quietMode.enter()}catch(cause:Exception){restoreQuietMode();throw cause}
            experiment=view;homeDashboard=null;setContentView(view)
            window.decorView.systemUiVisibility=View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            view.post{if(experiment===view)safe{view.begin()}}
        }
    }
    private fun showUpload(){
        if(experiment!=null || cameraBusy || deletingRecords || exportingRecords || uploadingRecords){toast("请等待当前操作完成");return}
        if(uploadDialog!=null)return
        io.execute { val records=runCatching { host.history() };ui { records.fold(onSuccess={ rows ->
            if(uploadDialog==null) {
                uploadDialog=CaptureUploadDialog(this,transfer,rows,{busy->uploadingRecords=busy},{uploadDialog=null})
                uploadDialog?.show()
            }
        },onFailure={showError(it)}) } }
    }
    private fun showHistory(){
        val form=panel("历史记录",1200,760)
        form.dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE or WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        val status=label("正在读取记录…");form.body.addView(status)
        val search=input("","history.search").apply{
            hint="搜索编号、姓名、日期或状态"
            inputType=InputType.TYPE_CLASS_TEXT
            imeOptions=android.view.inputmethod.EditorInfo.IME_ACTION_SEARCH
            setCompoundDrawablesRelative(NativeLineIcon("search",NativeStyle.muted).apply{setBounds(0,0,dp(16),dp(16))},null,null,null)
            compoundDrawablePadding=dp(8)
            isEnabled=false
        }
        val type=select(listOf("全部","实验","测试"),"history.filter").apply{isEnabled=false}
        val count=label("正在读取…",13f).apply{
            contentDescription="history.results-count";setTextColor(NativeStyle.muted)
            gravity=Gravity.END or Gravity.CENTER_VERTICAL;setSingleLine(true)
        }
        val searchRow=row();searchRow.addView(search,lp(0,48,1f));space(searchRow,12)
        searchRow.addView(type,lp(132,48));space(searchRow,12);searchRow.addView(count,lp(108,48))
        form.toolbar.addView(searchRow);gap(form.toolbar,12)
        val destination=label(exportFolderLabel(state.settings.storageRoot),14f,true).apply{
            setSingleLine(true);ellipsize=android.text.TextUtils.TruncateAt.MIDDLE
            tooltipText=text;setTextColor(Color.rgb(51,82,122))
            contentDescription="ZIP 导出目录：$text"
        }
        fun chooseDestination(afterSelection:((String)->Unit)?=null){
            pickFolder(state.settings.storageRoot){uri->
                commit{state.settings.storageRoot=uri}
                destination.text=exportFolderLabel(uri);destination.tooltipText=destination.text
                destination.contentDescription="ZIP 导出目录：${destination.text}"
                if(form.dialog.isShowing)afterSelection?.invoke(uri)
            }
        }
        val location=row().apply{
            setPadding(dp(14),dp(9),dp(14),dp(9))
            background=NativeStyle.shape(this@MainActivity,Color.rgb(240,245,251),10).apply{setStroke(0,Color.TRANSPARENT)}
        }
        val locationText=column()
        locationText.addView(label("ZIP 导出目录",12f).apply{setTextColor(NativeStyle.muted)},lp(-1,20))
        locationText.addView(destination,lp(-1,24))
        location.addView(locationText,lp(0,-2,1f));space(location)
        location.addView(button("选择目录","history.choose-export-folder"){chooseDestination()}.apply{
            NativeStyle.decorateButton(this,"folder","outline")
        },lp(120,48))
        form.toolbar.addView(location);gap(form.toolbar,16)
        fun divider(parent:LinearLayout){
            parent.addView(View(this).apply{
                setBackgroundColor(Color.rgb(220,231,245));importantForAccessibility=View.IMPORTANT_FOR_ACCESSIBILITY_NO
            },lp(-1,1))
        }
        var groups:List<CaptureHistoryGroup> = emptyList()
        var loaded=false
        fun render(){
            if(!loaded || !form.dialog.isShowing)return
            val mode=when(type.selectedItemPosition){1->"experiment";2->"test";else->""}
            val terms=search.text.toString().trim().split(Regex("\\s+")).filter{it.isNotBlank()}
            val visible=groups.filter{group->
                val searchable=group.records.joinToString(" "){record->
                    listOf(record.participantId,record.participantName,record.startedAt,
                        HistoryGrouping.status(record),if(record.mode=="experiment")"实验" else "测试",
                        record.number.toString()).joinToString(" ")
                }
                (mode.isEmpty() || group.first.mode==mode) && terms.all{searchable.contains(it,ignoreCase=true)}
            }
            count.text="${visible.size} / ${groups.size} 次记录"
            form.body.removeAllViews()
            (form.body.parent as? ScrollView)?.scrollTo(0,0)
            if(visible.isEmpty())form.body.addView(label(if(groups.isEmpty())"暂无采集记录。" else "没有匹配的记录，请更换关键词或筛选类型。"))
            visible.forEach{group->
                val record=group.first
                val item=column(14).apply{
                    background=NativeStyle.shape(this@MainActivity,Color.rgb(248,251,255),10).apply{
                        setStroke(dp(1),Color.rgb(204,220,243))
                    }
                }
                val person=if(record.participantName.isBlank())record.participantId else "${record.participantName}  ${record.participantId}"
                val heading=row()
                heading.addView(NativeStyle.icon(this,"person",20),lp(20,24));space(heading,8)
                heading.addView(label(person,16f,true).apply{
                    setSingleLine(true);ellipsize=android.text.TextUtils.TruncateAt.END
                    maxWidth=dp((resources.configuration.screenWidthDp/3).coerceIn(160,360))
                    tooltipText=person
                },lp(-2,28));space(heading,10)
                heading.addView(NativeStyle.badge(this,if(record.mode=="experiment")"实验" else "测试 ${record.number}"),lp(-2,22))
                heading.addView(View(this),lp(0,1,1f));space(heading,12)
                heading.addView(label(group.startedAt.replace('T',' ').take(19),12f).apply{
                    gravity=Gravity.END or Gravity.CENTER_VERTICAL;setTextColor(NativeStyle.muted)
                    setSingleLine(true);ellipsize=android.text.TextUtils.TruncateAt.END;tooltipText=group.startedAt
                },lp(164,28))
                item.addView(heading)
                if(record.mode=="experiment"){
                    val details=if(group.groupedExperiment)"现有 ${group.observedSegments} / ${group.expectedSegments} 段${if(group.observedSegments<group.expectedSegments)"（未齐）" else ""}" else "独立实验记录"
                    item.addView(label(details,13f).apply{
                        setTextColor(NativeStyle.muted);setPadding(dp(28),0,0,0)
                    },lp(-1,20))
                }
                gap(item,4);divider(item)
                group.records.forEachIndexed{index,part->
                    val actions=row();val detail=column()
                    val completed=part.stopReason=="completed" && part.acquisitionState!="recording_failed"
                    val failed=part.acquisitionState=="recording_failed"
                    val statusColor=if(completed)Color.rgb(5,169,126) else if(failed)NativeStyle.danger else NativeStyle.muted
                    actions.addView(NativeStyle.icon(this,if(completed)"check" else if(failed)"alert" else "clock",18,statusColor),lp(18,24));space(actions,8)
                    val partName=if(part.mode=="experiment")"第 ${part.number} 段" else "测试 ${part.number}"
                    detail.addView(label("$partName  ${HistoryGrouping.status(part)}",14f,true).apply{setTextColor(Color.rgb(51,82,122))},lp(-1,22))
                    detail.addView(label(part.startedAt.replace('T',' ').take(19),11f).apply{setTextColor(NativeStyle.muted)},lp(-1,18))
                    actions.addView(detail,lp(0,-2,1f));space(actions)
                    actions.addView(button("查看视频","history.video"){video(part.path)}.apply{
                        NativeStyle.decorateButton(this,"video","outline");textSize=13f
                    },lp(96,34))
                    item.addView(actions,lp(-1,44))
                    if(index<group.records.lastIndex)divider(item)
                }
                gap(item,8)
                val recordActions=row()
                recordActions.addView(button("导出 ZIP","history.export-zip",true){
                    if(storageValid(state.settings.storageRoot))exportHistoryZip(record.path,state.settings.storageRoot)
                    else chooseDestination{uri->exportHistoryZip(record.path,uri)}
                }.apply{NativeStyle.decorateButton(this,"download","primary")},lp(0,36,1f));space(recordActions,10)
                recordActions.addView(button("删除记录","history.delete-record"){
                    planHistoryDeletion(record.path,form.dialog)
                }.apply{NativeStyle.decorateButton(this,"trash","danger");textSize=13f},lp(104,36))
                item.addView(recordActions)
                form.body.addView(item);gap(form.body)
            }
        }
        search.addTextChangedListener(object:android.text.TextWatcher{
            override fun beforeTextChanged(value:CharSequence?,start:Int,count:Int,after:Int){}
            override fun onTextChanged(value:CharSequence?,start:Int,before:Int,count:Int){safe{render()}}
            override fun afterTextChanged(value:android.text.Editable?){}
        })
        type.onItemSelectedListener=listener{render()}
        io.execute{val result=runCatching{host.history()};ui{if(form.dialog.isShowing)result.fold(onSuccess={records->
            groups=HistoryGrouping.group(records);loaded=true;search.isEnabled=true;type.isEnabled=true;render()
        },onFailure={count.text="读取失败";status.text=it.message ?: "记录读取失败"})}}
        (form.footer.getChildAt(0) as? Button)?.text="关闭"
        action(form,"打开目录","history.open-folder",true){sharedFolder()}
        (form.footer.getChildAt(form.footer.childCount-1) as? Button)?.let{NativeStyle.decorateButton(it,"folder","primary")}
    }
    private fun planHistoryDeletion(path:String,manager:Dialog){
        if(cameraBusy || experiment!=null || deletingRecords || exportingRecords || uploadingRecords){toast("请等待当前操作完成后再删除记录");return}
        val deletion=HistoryRecordDeletion(this)
        var cancelled=false
        val scanning=AlertDialog.Builder(this).setTitle("正在核对记录")
            .setView(ProgressBar(this).apply{setPadding(dp(24),dp(24),dp(24),dp(24))})
            .setNegativeButton("取消"){_,_->cancelled=true}.create()
        scanning.setOnCancelListener{cancelled=true}
        dialogs.add(scanning);scanning.setOnDismissListener{dialogs.remove(scanning)};scanning.show()
        io.execute{
            val result=runCatching{deletion.plan(path)}
            ui{
                scanning.dismiss()
                if(!cancelled && manager.isShowing)result.fold(onSuccess={plan->
                    val subject=if(plan.mode=="experiment")"本次实验的 ${plan.sessionCount} 段记录" else "这次测试记录"
                    val warning=AlertDialog.Builder(this).setTitle("永久删除记录和文件？")
                        .setMessage("将删除$subject，包括原始视频、校准图片和采集数据。\n本机：${plan.localCount} 份　共享：${plan.sharedCount} 份\n\n删除后无法恢复。人员信息和已导出的 ZIP 会保留。")
                        .setNegativeButton("取消",null).setPositiveButton("永久删除"){_,_->safe{
                            if(cameraBusy || experiment!=null || deletingRecords || exportingRecords || uploadingRecords){toast("请等待当前操作完成后再删除记录");return@safe}
                            deletingRecords=true
                            val progress=AlertDialog.Builder(this).setTitle("正在删除记录")
                                .setView(ProgressBar(this)).setCancelable(false).create()
                            dialogs.add(progress);progress.setOnDismissListener{dialogs.remove(progress)};progress.show()
                            io.execute{
                                val removed=runCatching{deletion.delete(plan)}
                                ui{
                                    deletingRecords=false;progress.dismiss();manager.dismiss();showHistory()
                                    removed.fold(onSuccess={toast("记录及文件已删除")},onFailure={showError(it)})
                                }
                            }
                        }}.create()
                    dialogs.add(warning);warning.setOnDismissListener{dialogs.remove(warning)};warning.show()
                    warning.getButton(AlertDialog.BUTTON_POSITIVE).contentDescription="history.delete.confirm"
                    warning.getButton(AlertDialog.BUTTON_NEGATIVE).contentDescription="history.delete.cancel"
                    styleDeletionDialog(warning)
                },onFailure={showError(it)})
            }
        }
    }
    private fun exportFolderLabel(raw:String):String {
        if(raw.isBlank())return "尚未选择"
        return runCatching{DocumentsContract.getTreeDocumentId(Uri.parse(raw)).replace("primary:","内部存储 / ")}.getOrDefault(raw)
    }
    private fun exportHistoryZip(path:String,destination:String){
        if(exportingRecords || uploadingRecords || deletingRecords){toast("正在处理记录，请稍候");return}
        check(experiment==null){"请结束当前采集后再导出"}
        exportingRecords=true
        val progress=AlertDialog.Builder(this).setTitle("正在导出 ZIP").setView(ProgressBar(this)).setCancelable(false).create()
        dialogs.add(progress);progress.setOnDismissListener{dialogs.remove(progress)};progress.show()
        io.execute{
            val result=runCatching{HistoryZipExporter(this).export(path,destination)}
            ui{
                exportingRecords=false;progress.dismiss()
                result.fold(onSuccess={exported->
                    val included=if(exported.mode=="experiment")"已包含 ${exported.sessionCount} / ${exported.expectedSessionCount} 段实验记录\n\n" else ""
                    AlertDialog.Builder(this).setTitle("导出完成").setMessage(included+exported.name)
                        .setPositiveButton("完成",null).setNeutralButton("打开目录"){_,_->safe{sharedFolder()}}.show()
                },onFailure={showError(it)})
            }
        }
    }
    private fun sharedFolder(){
        if(state.settings.storageRoot.isBlank()){toast("尚未选择导出目录");return}
        val intent=Intent(Intent.ACTION_VIEW).setDataAndType(Uri.parse(state.settings.storageRoot),"vnd.android.document/directory").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        if(intent.resolveActivity(packageManager)!=null)startActivity(intent) else toast("请在系统文件管理器中打开所选导出目录")
    }
    private fun video(path:String){
        val file=File(path,"camera.mp4");if(!file.isFile){toast("这条记录没有可播放的视频");return}
        val dialog=Dialog(this).apply{requestWindowFeature(Window.FEATURE_NO_TITLE)}
        val card=column(24).apply{background=NativeStyle.shape(this@MainActivity)}
        val header=row();header.addView(label("原始视频",22f,true),lp(0,48,1f))
        header.addView(NativeStyle.closeButton(this){dialog.dismiss()},lp(48,48));card.addView(header);gap(card,12)
        val player=column().apply{contentDescription="history.player.container"}
        val viewport=FrameLayout(this).apply{contentDescription="history.player.viewport";setBackgroundColor(Color.BLACK)}
        val video=VideoView(this).apply{contentDescription="history.player"}
        viewport.addView(video,FrameLayout.LayoutParams(-1,-1,Gravity.CENTER))
        player.addView(viewport,lp(-1,0,1f))
        val controls=column(8).apply{background=NativeStyle.shape(this@MainActivity,NativeStyle.lightBlue,12)}
        val commands=row();val play=button("播放","history.player.play",true){}
        play.isEnabled=false;commands.addView(play,lp(88,48));space(commands,12)
        val position=label("0:00 / 0:00",15f).apply{gravity=Gravity.END or Gravity.CENTER_VERTICAL;contentDescription="history.player.time"}
        commands.addView(position,lp(0,48,1f));controls.addView(commands)
        val seek=SeekBar(this).apply{
            contentDescription="history.player.seek";max=1000;minimumHeight=dp(48);isEnabled=false
            progressTintList=ColorStateList.valueOf(NativeStyle.blue);thumbTintList=ColorStateList.valueOf(NativeStyle.blue)
        }
        controls.addView(seek,lp(-1,48));player.addView(controls,lp(-1,-2))
        card.addView(player,lp(-1,0,1f));gap(card,12)
        val footer=row().apply{gravity=Gravity.END}
        footer.addView(button("关闭","history.player.close"){dialog.dismiss()},lp(104,48));card.addView(footer)
        var closed=false;var prepared=false;var dragging=false;var pendingSeek:Int?=null
        var playbackMedia:android.media.MediaPlayer?=null
        var videoWidth=0;var videoHeight=0
        fun resizeVideo(){
            val size=VideoPlaybackLayout.contain(viewport.width,viewport.height,videoWidth,videoHeight)
            if(size.width>0 && size.height>0){
                val current=video.layoutParams
                if(current.width!=size.width || current.height!=size.height)
                    video.layoutParams=FrameLayout.LayoutParams(size.width,size.height,Gravity.CENTER)
            }
        }
        fun showPosition(at:Int,duration:Int){
            val value="${VideoPlaybackLayout.time(at)} / ${VideoPlaybackLayout.time(duration)}"
            if(position.text.toString()!=value)position.text=value
        }
        fun update(){
            if(closed || !prepared)return
            val duration=video.duration.coerceAtLeast(0)
            val at=(pendingSeek ?: video.currentPosition).coerceIn(0,duration)
            if(!dragging){
                val target=VideoPlaybackLayout.progress(at,duration)
                if(seek.progress!=target)seek.progress=target
                showPosition(at,duration)
            }
            val caption=if(video.isPlaying)"暂停" else "播放"
            if(play.text.toString()!=caption)play.text=caption
        }
        val handler=android.os.Handler(android.os.Looper.getMainLooper())
        val ticker=object:Runnable{override fun run(){if(!closed && dialog.isShowing){update();handler.postDelayed(this,200)}}}
        viewport.addOnLayoutChangeListener{_,_,_,_,_,_,_,_,_->resizeVideo()}
        play.setOnClickListener{safe{
            if(prepared && !closed){
                if(video.isPlaying)video.pause() else{if(video.currentPosition>=video.duration)video.seekTo(0);video.start()}
                update()
            }
        }}
        seek.setOnSeekBarChangeListener(object:SeekBar.OnSeekBarChangeListener{
            override fun onStartTrackingTouch(seekBar:SeekBar){dragging=true;seekBar.parent?.requestDisallowInterceptTouchEvent(true)}
            override fun onProgressChanged(seekBar:SeekBar,progress:Int,fromUser:Boolean){
                if(fromUser && prepared && !closed)showPosition(VideoPlaybackLayout.seekMillis(progress,video.duration),video.duration)
            }
            override fun onStopTrackingTouch(seekBar:SeekBar){
                if(prepared && !closed){
                    val at=VideoPlaybackLayout.seekMillis(seekBar.progress,video.duration)
                    // VideoView.seekTo(Int) uses the previous sync frame, which
                    // can jump far back in a recording with sparse keyframes.
                    playbackMedia?.let{media->
                        try{
                            pendingSeek=at;media.seekTo(at.toLong(),android.media.MediaPlayer.SEEK_CLOSEST)
                            showPosition(at,video.duration)
                        }catch(_:IllegalStateException){
                            // VideoView releases its player when the surface is
                            // destroyed, before a replacement is prepared.
                            pendingSeek=null;prepared=false;playbackMedia=null
                            play.isEnabled=false;seek.isEnabled=false
                        }
                    }
                }
                dragging=false;seekBar.parent?.requestDisallowInterceptTouchEvent(false)
            }
        })
        video.setOnPreparedListener{media->
            if(!closed){
                playbackMedia=media;prepared=true;videoWidth=media.videoWidth;videoHeight=media.videoHeight;resizeVideo()
                media.setOnSeekCompleteListener{if(!closed){pendingSeek=null;update()}}
                play.isEnabled=true;seek.isEnabled=video.duration>0;video.start();update()
            }
        }
        video.setOnCompletionListener{pendingSeek=null;update()}
        video.setOnErrorListener{_,_,_->
            prepared=false;playbackMedia=null;play.isEnabled=false;seek.isEnabled=false;position.text="视频无法播放"
            toast("该视频尚未完成或无法播放");true
        }
        dialog.setContentView(card);dialogs.add(dialog)
        dialog.setOnDismissListener{
            closed=true;handler.removeCallbacks(ticker);dialogs.remove(dialog)
            playbackMedia?.setOnSeekCompleteListener(null);playbackMedia=null
            video.setOnPreparedListener(null);video.setOnCompletionListener(null);video.setOnErrorListener(null);video.stopPlayback()
        }
        dialog.show();dialog.window?.setBackgroundDrawableResource(android.R.color.transparent)
        dialog.window?.setLayout(minOf(resources.displayMetrics.widthPixels-dp(2*NativeStyle.screenGutter(this)),dp(1000)),
            minOf(dp(680),(resources.displayMetrics.heightPixels-dp(64)).coerceAtLeast(dp(300))))
        video.setVideoURI(Uri.fromFile(file));handler.post(ticker)
    }
    override fun onRequestPermissionsResult(requestCode:Int,permissions:Array<out String>,grantResults:IntArray){
        super.onRequestPermissionsResult(requestCode,permissions,grantResults)
        if(requestCode==41){val action=permissionAction;permissionAction=null;if(grantResults.isNotEmpty() && grantResults.all{it==PackageManager.PERMISSION_GRANTED})ui{action?.invoke()} else toast("相机权限未获得，请授权后重试")}
    }
    @Deprecated("Activity result compatibility")
    override fun onActivityResult(requestCode:Int,resultCode:Int,data:Intent?){
        super.onActivityResult(requestCode,resultCode,data)
        if(requestCode==64){if(quietMode.granted)toast("免打扰已授权") else toast("未授权免打扰，采集前需要完成授权");return}
        if(requestCode==62){val action=folderAction;folderAction=null;if(resultCode==RESULT_OK && data?.data!=null)safe{
            val required=Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
            if(data.flags and required!=required)throw IllegalArgumentException("请选择同时允许读取和写入的共享文件夹")
            val uri=data.data!!;contentResolver.takePersistableUriPermission(uri,required)
            if(!storageValid(uri.toString()))throw IllegalArgumentException("文件夹不可读写，请选择其他目录")
            action?.invoke(uri.toString())
        }}else if(requestCode==63){val action=imageAction;imageAction=null;if(resultCode==RESULT_OK && data?.data!=null)safe{action?.invoke(StimulusDrawing.importImage(this,data.data!!).toString())}}
    }
    @Deprecated("Activity back compatibility") override fun onBackPressed(){experiment?.requestExit() ?: super.onBackPressed()}
    override fun onPause(){super.onPause();experiment?.pauseForBackground();restoreQuietMode()}
    private fun restoreQuietMode(){
        if(::quietMode.isInitialized)runCatching{quietMode.leave()}.onFailure{toast("免打扰恢复未完成，请在系统设置中关闭采集免打扰")}
    }
    override fun onStop(){restoreQuietMode();super.onStop()}
    override fun onResume(){
        super.onResume()
        if(quietMode.granted)runCatching{quietMode.enter()}.onFailure{toast("免打扰未能开启，请检查系统授权")}
        experiment?.let{active->
            try{quietMode.enter();active.resumeFromBackground()}
            catch(cause:Exception){active.flow.error(cause.message ?: "无法启用采集免打扰，请结束并保存")}
        }
    }
    override fun onDestroy(){
        destroying=true;dialogs.toList().forEach{it.dismiss()};dialogs.clear();folderAction=null;imageAction=null;permissionAction=null
        uploadDialog?.dismiss();uploadDialog=null;homeDashboard=null
        if(::transfer.isInitialized)transfer.close()
        restoreQuietMode()
        val active=experiment;if(active!=null)active.dispose() else if(::host.isInitialized)host.release()
        io.shutdown();super.onDestroy()
    }
}
