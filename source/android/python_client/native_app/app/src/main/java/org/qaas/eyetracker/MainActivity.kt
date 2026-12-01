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
    private var destroying = false
    private class InvalidForm : RuntimeException()
    private data class Panel(val dialog: Dialog, val body: LinearLayout, val footer: LinearLayout)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        quietMode=CaptureQuietMode(this)
        runCatching{quietMode.leave()}
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        host = AppController(this)
        transfer = CaptureTransferClient(this)
        transfer.start { snapshot -> uploadDialog?.update(snapshot) }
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
    private fun select(values: List<String>, key: String, position: Int = 0) = Spinner(this).apply {
        contentDescription = key; minimumHeight = dp(48)
        adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, values)
        background = NativeStyle.shape(this@MainActivity, Color.rgb(247, 250, 255), 10)
        setSelection(position.coerceIn(0, (values.size-1).coerceAtLeast(0)), false)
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
        val card=column(24).apply { background=NativeStyle.shape(this@MainActivity) }
        val header=row();header.addView(label(title,22f,true),lp(0,48,1f))
        header.addView(NativeStyle.closeButton(this){dialog.dismiss()},lp(48,48))
        card.addView(header);gap(card,16)
        val body=column();val scroll=ScrollView(this).apply { addView(body,ViewGroup.LayoutParams(-1,-2)) }
        card.addView(scroll,lp(-1,0,1f));gap(card,16)
        val footer=row().apply { gravity=Gravity.END }
        footer.addView(button("取消","action.cancel"){dialog.dismiss()},lp(104,48));card.addView(footer,lp())
        dialog.setContentView(card);dialogs.add(dialog)
        dialog.setOnDismissListener { dialogs.remove(dialog);dismissed?.invoke() }
        dialog.show();dialog.window?.setBackgroundDrawableResource(android.R.color.transparent)
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        dialog.window?.setLayout(minOf(resources.displayMetrics.widthPixels-dp(2*NativeStyle.screenGutter(this)),dp(widthDp)), minOf(dp(heightDp),(resources.displayMetrics.heightPixels-dp(64)).coerceAtLeast(dp(240))))
        return Panel(dialog,body,footer)
    }
    private fun action(panel: Panel, caption: String, key: String, primary: Boolean = false, handler: () -> Unit) {
        space(panel.footer);panel.footer.addView(button(caption,key,primary,handler),lp(116,48))
    }
    private fun invalid(field: EditText, message: String): Nothing { field.error=message;field.requestFocus();throw InvalidForm() }
    private fun number(field: EditText, minimum: Double, maximum: Double): Double {
        val value=field.text.toString().trim().toDoubleOrNull()
        if(value==null || !value.isFinite() || value<minimum || value>maximum)invalid(field,"请输入 $minimum 至 $maximum 的有效数字")
        return value
    }
    private fun section(body:LinearLayout,title:String){gap(body,16);body.addView(label(title,19f,true),lp(-1,36))}

    private fun showHome() {
        window.decorView.systemUiVisibility=View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
        val outer=FrameLayout(this).apply {
            setBackgroundColor(NativeStyle.background);fitsSystemWindows=true
            val inset=dp(NativeStyle.screenGutter(this@MainActivity));setPadding(inset,dp(32),inset,dp(32))
        }
        val page=column()
        val header=row()
        val logo=ImageView(this).apply { contentDescription="QAAS Eyetracker";scaleType=ImageView.ScaleType.FIT_CENTER;assets.open("logo_r2.png").use{setImageBitmap(BitmapFactory.decodeStream(it))} }
        header.addView(logo,lp(270,48));header.addView(View(this),lp(0,1,1f))
        header.addView(button("历史记录","home.history"){showHistory()},lp(120,48));space(header)
        header.addView(button("数据上传","home.upload"){showUpload()},lp(120,48));space(header)
        header.addView(button("设置","home.settings"){showSettings()},lp(96,48));page.addView(header,lp(-1,56));gap(page,32)
        val work=row().apply{gravity=Gravity.TOP};val nav=column()
        listOf("experiment" to "实验","test" to "测试").forEach{(mode,caption)->
            nav.addView(button(caption,"nav.$mode",state.mode==mode){commit{state.mode=mode};showHome()},lp(-1,52));gap(nav)
        }
        work.addView(nav,lp(120,-1));space(work,24)
        val center=FrameLayout(this);val card=column(32).apply{background=NativeStyle.shape(this@MainActivity)}
        card.addView(label(if(state.mode=="test")"测试" else "实验",23f,true),lp(-1,36));gap(card,24)
        card.addView(label("人员",16f,true),lp(-1,30));val people=state.people.toList()
        val persons=select(listOf("请选择人员")+people.map{if(it.name.isBlank())it.id else "${it.name}  ${it.id}"},"home.participant",people.indexOfFirst{it.id==state.selectedParticipantId}+1)
        persons.onItemSelectedListener=listener{position->val id=people.getOrNull(position-1)?.id ?: "";if(id!=state.selectedParticipantId)commit{state.selectedParticipantId=id}}
        val personRow=row();personRow.addView(persons,lp(0,52,1f));space(personRow)
        personRow.addView(button("新增","home.add-person"){editPerson()},lp(88,52));space(personRow)
        personRow.addView(button("管理","home.people"){managePeople()},lp(88,52));card.addView(personRow);gap(card,24)
        card.addView(label("方案",16f,true),lp(-1,30));val schemes=state.schemesForMode().toList()
        val chosen=state.schemeForMode();val plans=select(schemes.map{it.displayName(state.mode)},"home.scheme",schemes.indexOfFirst{it.id==chosen.id})
        plans.onItemSelectedListener=listener{position->schemes.getOrNull(position)?.let{if(it.id!=state.selectedSchemeIds[state.mode])commit{state.selectedSchemeIds[state.mode]=it.id}}}
        val schemeRow=row();schemeRow.addView(plans,lp(0,52,1f));space(schemeRow)
        schemeRow.addView(button("编辑","home.edit-scheme"){editScheme(state.schemeForMode())},lp(88,52));space(schemeRow)
        schemeRow.addView(button("管理","home.schemes"){manageSchemes()},lp(88,52));card.addView(schemeRow);gap(card,32)
        card.addView(button(if(state.mode=="test")"开始测试" else "开始实验","home.start",true){begin()},lp(-1,56))
        val scroll=ScrollView(this).apply{addView(card,ViewGroup.LayoutParams(-1,-2))}
        center.addView(scroll,FrameLayout.LayoutParams(-1,-2,Gravity.TOP))
        work.addView(center,lp(0,-1,1f));page.addView(work,lp(-1,0,1f))
        val width=minOf(dp(1120),resources.displayMetrics.widthPixels-dp(2*NativeStyle.screenGutter(this)))
        outer.addView(page,FrameLayout.LayoutParams(width,-1,Gravity.TOP or Gravity.CENTER_HORIZONTAL))
        setContentView(outer)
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
            if(state.schemesForMode(mode).any{it.id!=draft.id && it.name==draft.name})throw IllegalArgumentException("该方案名称已存在")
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
        val form=panel("设置"){
            dismissed=true;host.bindPreview(null)
            if(opened && experiment==null && !destroying){cameraBusy=true;closePreview()}
        }
        section(form.body,"相机")
        val status=label("",16f).apply{contentDescription="settings.camera-status";visibility=View.GONE};form.body.addView(status)
        fun cameraStatus(value:String){status.text=value;status.visibility=if(value.isBlank())View.GONE else View.VISIBLE}
        val slots=row();val cameraSlot=column();val fpsSlot=column();slots.addView(cameraSlot,lp(0,-2,3f));space(slots);slots.addView(fpsSlot,lp(0,-2,1f));form.body.addView(slots);gap(form.body)
        var options:List<CameraOption> = emptyList();var chosen=0;var selectedRate=draft.cameraFps;var rateSelector:Spinner?=null;var cameraSelector:Spinner?=null
        var activeCamera:Pair<String,Int>?=null
        val preview=TextureView(this).apply{contentDescription="settings.camera-preview";visibility=View.GONE};form.body.addView(preview,lp(-1,200));gap(form.body)
        fun openPreview(){
            if(dismissed || switching || discovering)return
            val option=options.getOrNull(chosen) ?: return
            val requested=option.id to selectedRate
            if(activeCamera==requested){cameraStatus("");return}
            switching=true;opened=true;preview.visibility=View.VISIBLE;host.bindPreview(preview);cameraStatus("正在连接相机")
            host.applyCamera(requested.first,requested.second){result->ui{
                switching=false
                if(dismissed)closePreview() else{
                    result.fold(onSuccess={
                        activeCamera=requested;draft.cameraId=requested.first;draft.cameraFps=requested.second
                        host.setPreviewTransform(0,false,true);cameraStatus("")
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
            fpsSlot.addView(selector,lp(-1,48))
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
                    discovering=true
                    host.listCameras{result->ui{
                        discovering=false
                        if(!dismissed)result.fold(onSuccess={values->
                            options=values;activeCamera=null;cameraSelector=null;rateSelector=null;cameraSlot.removeAllViews();fpsSlot.removeAllViews()
                            if(values.isEmpty()){
                                activeCamera=null;preview.visibility=View.GONE;host.bindPreview(null);cameraStatus("未找到可用相机")
                            } else{
                                val initial=values.indexOfFirst{it.id==draft.cameraId}.coerceAtLeast(0)
                                val cameras=select(values.map{it.label},"settings.camera",initial);cameraSelector=cameras
                                cameraSlot.addView(cameras,lp(-1,48));rates(initial)
                                cameras.onItemSelectedListener=listener{position->if(cameraSelector===cameras && position!=chosen && position in options.indices){rates(position);openPreview()}}
                                openPreview()
                            }
                        },onFailure={cameraStatus(it.message ?: "查找失败")})
                    }}
                }
            }
        }
        val controls=row().apply{gravity=Gravity.END}
        controls.addView(button("重新检测","settings.find-camera"){discoverCameras()},lp(128,48));form.body.addView(controls)
        section(form.body,"屏幕参数")
        val widthMm=input(draft.screenWidthMm.toString(),"settings.width-mm",true)
        val heightMm=input(draft.screenHeightMm.toString(),"settings.height-mm",true)
        fieldPair(form.body,"屏幕宽度（毫米）",widthMm,"屏幕高度（毫米）",heightMm)
        val widthPx=input(draft.screenWidthPx.toString(),"settings.width-px",true)
        val heightPx=input(draft.screenHeightPx.toString(),"settings.height-px",true)
        fieldPair(form.body,"分辨率宽度（像素）",widthPx,"分辨率高度（像素）",heightPx)
        form.body.addView(button("使用当前分辨率","settings.current-resolution"){val metrics=android.util.DisplayMetrics();windowManager.defaultDisplay.getRealMetrics(metrics);widthPx.setText(metrics.widthPixels.toString());heightPx.setText(metrics.heightPixels.toString())},lp(-1,48))
        section(form.body,"数据与导出")
        form.body.addView(label("采集数据目录",16f,true));gap(form.body,8)
        form.body.addView(label(File(getExternalFilesDir(null) ?: filesDir,"QAAS-Eyetracker").absolutePath,16f).apply{setTextIsSelectable(true)});gap(form.body)
        form.body.addView(label("ZIP 导出目录",16f,true));gap(form.body,8)
        val folder=label(exportFolderLabel(draft.storageRoot),16f).apply{setTextIsSelectable(true)};form.body.addView(folder);gap(form.body)
        form.body.addView(button("选择导出目录","settings.choose-folder"){pickFolder(draft.storageRoot){uri->if(!dismissed){draft.storageRoot=uri;folder.text=exportFolderLabel(uri)}}},lp(-1,48))
        section(form.body,"开始方式")
        val start=select(listOf("点击开始按钮","触摸任意位置（含鼠标）"),"settings.start-mode",if(draft.startControl=="touch")1 else 0);field(form.body,"校准后开始录制",start)
        section(form.body,"同步标记")
        val lsl=CheckBox(this).apply{text="启用局域网 LSL 标记";textSize=16f;minHeight=dp(48);buttonTintList=ColorStateList.valueOf(NativeStyle.blue);contentDescription="settings.lsl";isChecked=draft.lslEnabled};form.body.addView(lsl)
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
        },0,lp(128,48))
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
            experiment=view;setContentView(view)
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
        val form=panel("历史记录",1000);val status=label("正在读取记录…");form.body.addView(status)
        var destination:TextView?=null
        fun chooseDestination(afterSelection:((String)->Unit)?=null){
            pickFolder(state.settings.storageRoot){uri->
                commit{state.settings.storageRoot=uri}
                destination?.text=exportFolderLabel(uri)
                if(form.dialog.isShowing)afterSelection?.invoke(uri)
            }
        }
        io.execute{val result=runCatching{host.history()};ui{if(form.dialog.isShowing)result.fold(onSuccess={records->
            form.body.removeAllViews()
            val location=row();val locationText=column()
            locationText.addView(label("ZIP 导出目录",16f,true));gap(locationText,6)
            destination=label(exportFolderLabel(state.settings.storageRoot),16f).apply{setTextIsSelectable(true)}
            locationText.addView(destination)
            location.addView(locationText,lp(0,-2,1f));space(location)
            location.addView(button("选择目录","history.choose-export-folder"){chooseDestination()},lp(120,48))
            form.body.addView(location);gap(form.body,20)
            if(records.isEmpty())form.body.addView(label("暂无采集记录。"))
            HistoryGrouping.group(records).forEach{group->
                val record=group.first
                val item=column(12).apply{background=NativeStyle.shape(this@MainActivity,NativeStyle.lightBlue)}
                val person=if(record.participantName.isBlank())record.participantId else "${record.participantName}  ${record.participantId}"
                val title=when {
                    group.groupedExperiment->"实验 · 现有 ${group.observedSegments} / ${group.expectedSegments} 段${if(group.observedSegments<group.expectedSegments)"（未齐）" else ""}"
                    record.mode=="experiment"->"实验 · 独立旧记录"
                    else->"测试 ${record.number}"
                }
                item.addView(label(person,17f,true));item.addView(label("${group.startedAt}  $title",16f));gap(item)
                group.records.forEach{part->
                    val actions=row();val detail=column()
                    val partName=if(part.mode=="experiment")"第 ${part.number} 段" else "测试 ${part.number}"
                    detail.addView(label("$partName · ${HistoryGrouping.status(part)}",16f,true))
                    detail.addView(label(part.startedAt,14f))
                    actions.addView(detail,lp(0,-2,1f));space(actions)
                    actions.addView(button("查看视频","history.video"){video(part.path)},lp(120,48))
                    item.addView(actions);gap(item,8)
                }
                val exportCaption=if(group.groupedExperiment)"导出本次实验 ZIP" else "导出 ZIP"
                val recordActions=row()
                recordActions.addView(button(exportCaption,"history.export-zip",true){
                    if(storageValid(state.settings.storageRoot))exportHistoryZip(record.path,state.settings.storageRoot)
                    else chooseDestination{uri->exportHistoryZip(record.path,uri)}
                },lp(0,48,1f));space(recordActions)
                recordActions.addView(button("删除记录","history.delete-record"){
                    planHistoryDeletion(record.path,form.dialog)
                }.apply{NativeStyle.styleActionButton(this,destructive=true)},lp(120,48))
                item.addView(recordActions)
                form.body.addView(item);gap(form.body)
            }
        },onFailure={status.text=it.message ?: "记录读取失败"})}}
        (form.footer.getChildAt(0) as? Button)?.text="关闭"
        action(form,"打开目录","history.open-folder"){sharedFolder()}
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
        uploadDialog?.dismiss();uploadDialog=null
        if(::transfer.isInitialized)transfer.close()
        restoreQuietMode()
        val active=experiment;if(active!=null)active.dispose() else if(::host.isInitialized)host.release()
        io.shutdown();super.onDestroy()
    }
}
