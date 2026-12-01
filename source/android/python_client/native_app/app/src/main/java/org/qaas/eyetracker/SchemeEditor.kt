package org.qaas.eyetracker

import android.app.Activity
import android.app.AlertDialog
import android.app.Dialog
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.drawable.RippleDrawable
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.view.accessibility.AccessibilityNodeInfo
import android.widget.*
import kotlin.math.min

/** Isolated draft editor. No control mutates the selected saved scheme. */
class SchemeEditor(
    private val activity: Activity,
    private val mode: String,
    private val original: CaptureScheme,
    private val pickImage: ((String) -> Unit) -> Unit,
    private val onSave: (CaptureScheme) -> Unit
) {
    private var draft = CaptureScheme.fromJson(CaptureJson.copy(original.toJson()), mode)
    private var initialSizes = MarkerSizePolicy.foldDisplayScale(draft)
    private val writers = mutableListOf<(CaptureScheme) -> Unit>()
    private val inputs = mutableMapOf<String, EditText>()
    private val markerControls = mutableListOf<NativeMarkerSizeControl>()
    private var previewBackground = runCatching { Color.parseColor(draft.backgroundColor) }.getOrDefault(Color.BLACK)
    private lateinit var dialog: Dialog
    private lateinit var scroll: ScrollView
    private lateinit var formRoot: LinearLayout
    private lateinit var form: LinearLayout
    private lateinit var error: TextView
    private var schemeHeading: TextView? = null
    private var building = true
    private var formGeneration = 0
    private fun dp(value: Int) = NativeStyle.dp(activity, value)
    private val wide get() = activity.resources.configuration.screenWidthDp >= 650
    private class FieldError(message: String, val field: View) : IllegalArgumentException(message)

    fun show() {
        if (::dialog.isInitialized && dialog.isShowing) return
        val currentDialog = Dialog(activity)
        dialog = currentDialog
        currentDialog.setOnDismissListener { if (dialog === currentDialog) formGeneration++ }
        renderContent()
    }

    private fun isCurrentForm(generation: Int, owner: Dialog) =
        dialog === owner && owner.isShowing && generation == formGeneration

    private fun renderContent() {
        writers.clear(); inputs.clear(); markerControls.clear(); building = true
        formGeneration++
        val root = NativeStyle.column(activity, 24).apply {
            background = NativeStyle.shape(activity, NativeStyle.surface, 22)
            isFocusableInTouchMode = true
        }
        val header = NativeStyle.row(activity)
        val heading = NativeStyle.column(activity).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(NativeStyle.text(activity, if (mode == "test") draft.displayName(mode) else "实验方案", 22f, true).also {
                schemeHeading = it; it.contentDescription = "scheme.display-name"
            })
        }
        header.addView(heading, LinearLayout.LayoutParams(0, dp(48), 1f))
        header.addView(CloseButton(activity).apply {
            contentDescription = "scheme.close"; setOnClickListener { dialog.dismiss() }
        }, LinearLayout.LayoutParams(dp(48), dp(48)))
        root.addView(header)
        formRoot = NativeStyle.column(activity)
        scroll = ScrollView(activity).apply {
            contentDescription = "scheme.form"; isFillViewport = false
            clipToPadding = false; setPadding(0, dp(4), 0, dp(8)); addView(formRoot)
        }
        root.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))

        section("基本设置", first = true)
        val nameField = textField("方案名称", "name", draft.name) { value, scheme -> scheme.name = value.trim() }
        if(mode == "test") watchDisplayName(nameField)
        section(if (mode == "test") "测试流程" else "实验流程")
        if (mode == "test") testFields() else experimentFields()

        section("个人校准")
        selection("校准点数", "calibration_points", listOf("0", "5", "9"), listOf("不校准", "5 点", "9 点"), draft.calibrationPoints.toString()) { value, scheme -> scheme.calibrationPoints = value.toInt() }
        numberField("开始 / 校准倒计时（秒）", "countdown_s", draft.countdownS, minimum = 0.0) { value, scheme -> scheme.countdownS = value }
        numberField("每点呈现时长（秒）", "calibration_dwell_s", draft.calibrationDwellS, minimum = .001) { value, scheme -> scheme.calibrationDwellS = value }
        pair(
            numberBox("开头排除（ms）", "calibration_exclude_start_ms", draft.calibrationExcludeStartMs.toDouble(), integer = true, minimum = 0.0) { value, scheme -> scheme.calibrationExcludeStartMs = value.toInt() },
            numberBox("末尾排除（ms）", "calibration_exclude_end_ms", draft.calibrationExcludeEndMs.toDouble(), integer = true, minimum = 0.0) { value, scheme -> scheme.calibrationExcludeEndMs = value.toInt() }
        )

        section(if (mode == "test") "校准与测试标记" else "校准标记")
        markerFields(false)
        if (mode != "test") {
            section("实验注视标记")
            check("启用单点注视", "fixation_enabled", draft.fixationEnabled) { value, scheme -> scheme.fixationEnabled = value }
            markerFields(true)
        }

        section("背景")
        backgroundFields()

        section("标注位置")
        pair(
            numberBox("横向位置（0–1）", "target_x", draft.targetX, minimum = 0.0, maximum = 1.0) { value, scheme -> scheme.targetX = value },
            numberBox("纵向位置（0–1）", "target_y", draft.targetY, minimum = 0.0, maximum = 1.0) { value, scheme -> scheme.targetY = value }
        )
        addButton("预览并设置位置", "preview") { showPreview() }

        error = NativeStyle.text(activity, "", 14f).apply {
            contentDescription = "scheme.error"; setTextColor(NativeStyle.danger)
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            visibility = View.GONE; setPadding(0, dp(8), 0, dp(8))
        }
        root.addView(error, LinearLayout.LayoutParams(-1, -2))
        val footer = NativeStyle.row(activity).apply { gravity = Gravity.END; setPadding(0, dp(20), 0, 0) }
        footer.addView(NativeStyle.button(activity, "恢复默认").apply {
            contentDescription = "scheme.reset"; setOnClickListener { confirmReset() }
        }, LinearLayout.LayoutParams(dp(120), dp(48)))
        footer.addView(Space(activity), LinearLayout.LayoutParams(0, dp(1), 1f))
        footer.addView(NativeStyle.button(activity, "取消").apply {
            contentDescription = "scheme.cancel"; setOnClickListener { dialog.dismiss() }
        }, LinearLayout.LayoutParams(dp(112), dp(48)))
        footer.addView(NativeStyle.gap(activity, vertical = false))
        footer.addView(NativeStyle.button(activity, "保存", true).apply {
            contentDescription = "scheme.save"
            setOnClickListener {
                try {
                    val saved = collect()
                    saved.validate()
                    if (saved.backgroundMode == "image" && saved.backgroundImageUri.isBlank()) throw FieldError("请先选择背景图片", inputs.getValue("background_image_uri"))
                    onSave(saved)
                    dialog.dismiss()
                } catch (cause: Exception) { showError(cause) }
            }
        }, LinearLayout.LayoutParams(dp(112), dp(48)))
        root.addView(footer)
        dialog.setContentView(root)
        dialog.setCanceledOnTouchOutside(false)
        dialog.window?.setBackgroundDrawableResource(android.R.color.transparent)
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE or WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        dialog.show()
        dialog.window?.setLayout(min(activity.resources.displayMetrics.widthPixels - dp(2*NativeStyle.screenGutter(activity)), dp(1020)),
            activity.resources.displayMetrics.heightPixels - dp(64))
        root.requestFocus()
        building = false
    }

    private fun confirmReset() {
        val generation = formGeneration
        val owner = dialog
        val popup = AlertDialog.Builder(activity).setTitle("恢复默认方案？")
            .setMessage("将当前编辑页恢复为默认参数，并保留方案名称。点击“保存”后生效。")
            .setNegativeButton("取消", null)
            .setPositiveButton("恢复默认", null).create()
        popup.setOnShowListener {
            popup.window?.setBackgroundDrawable(NativeStyle.shape(activity))
            popup.getButton(AlertDialog.BUTTON_NEGATIVE).apply {
                contentDescription = "scheme.reset.cancel"; minHeight = dp(48); setTextColor(NativeStyle.ink)
            }
            popup.getButton(AlertDialog.BUTTON_POSITIVE).apply {
                contentDescription = "scheme.reset.confirm"; minHeight = dp(48); setTextColor(NativeStyle.blue)
                setOnClickListener {
                    if (!isCurrentForm(generation, owner)) {
                        popup.dismiss()
                        return@setOnClickListener
                    }
                    // Read only the name: invalid unfinished numeric input must
                    // not prevent a user from restoring this draft.
                    draft = SchemeDefaults.resetDraft(mode, draft, inputs.getValue("name").text.toString())
                    initialSizes = MarkerSizePolicy.foldDisplayScale(draft)
                    previewBackground = Color.parseColor(draft.backgroundColor)
                    popup.dismiss()
                    renderContent()
                }
            }
        }
        popup.show()
    }

    private fun collect(): CaptureScheme = CaptureScheme.fromJson(draft.toJson(), mode).also { result -> writers.forEach { it(result) } }
    private fun section(title: String, first: Boolean = false) {
        val card = NativeStyle.column(activity).apply {
            background = NativeStyle.shape(activity, NativeStyle.background, 16)
            setPadding(dp(16), dp(12), dp(16), dp(4))
        }
        formRoot.addView(card, LinearLayout.LayoutParams(-1, -2).apply { if (!first) topMargin = dp(12) })
        form = card
        form.addView(NativeStyle.text(activity, title, 19f, true).apply {
            setTextColor(NativeStyle.blue)
        }, LinearLayout.LayoutParams(-1, dp(34)))
    }
    private fun box(label: String, child: View): LinearLayout = NativeStyle.column(activity).apply {
        addView(NativeStyle.text(activity, label, 14f), LinearLayout.LayoutParams(-1, dp(29)))
        addView(child, LinearLayout.LayoutParams(-1, dp(48)))
        setPadding(0, 0, 0, dp(12))
    }
    private fun pair(first: View, second: View) {
        if (!wide) { form.addView(first); form.addView(second); return }
        val row = NativeStyle.row(activity)
        row.addView(first, LinearLayout.LayoutParams(0, -2, 1f))
        row.addView(NativeStyle.gap(activity, vertical = false, size = 16))
        row.addView(second, LinearLayout.LayoutParams(0, -2, 1f))
        form.addView(row)
    }
    private fun input(value: String, key: String, numeric: Boolean = false, integer: Boolean = false): EditText = NativeStyle.input(activity, value).apply {
        contentDescription = "scheme.$key"; inputs[key] = this
        if (numeric) inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_SIGNED or (if (integer) 0 else InputType.TYPE_NUMBER_FLAG_DECIMAL)
        setSelectAllOnFocus(true)
        addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) { error = null }
            override fun afterTextChanged(s: Editable?) {}
        })
    }
    private fun textField(label: String, key: String, value: String, write: (String, CaptureScheme) -> Unit): EditText {
        val field = input(value, key)
        writers.add { write(field.text.toString(), it) }
        form.addView(box(label, field))
        return field
    }
    private fun numberBox(label: String, key: String, value: Double, integer: Boolean = false,
                          minimum: Double = -Double.MAX_VALUE, maximum: Double = Double.MAX_VALUE,
                          active: () -> Boolean = { true },
                          write: (Double, CaptureScheme) -> Unit): LinearLayout {
        val field = input(format(value), key, true, integer)
        writers.add { scheme -> if (active()) write(readNumber(field, label, minimum, maximum, integer), scheme) }
        return box(label, field)
    }
    private fun numberField(label: String, key: String, value: Double, integer: Boolean = false,
                            minimum: Double = -Double.MAX_VALUE, maximum: Double = Double.MAX_VALUE,
                            active: () -> Boolean = { true },
                            write: (Double, CaptureScheme) -> Unit): EditText {
        form.addView(numberBox(label, key, value, integer, minimum, maximum, active, write))
        return inputs.getValue(key)
    }
    private fun readNumber(field: EditText, label: String, low: Double, high: Double, integer: Boolean): Double {
        val text = field.text.toString().trim()
        val value = text.toDoubleOrNull()
        if (value == null || !value.isFinite() || value < low || value > high || (integer && (text.toLongOrNull() == null || value > Int.MAX_VALUE)))
            throw FieldError("$label：请输入${if (integer) "有效整数" else "有效数值"}", field)
        return value
    }
    private fun selection(label: String, key: String, values: List<String>, labels: List<String>, selected: String,
                          onChanged: (String) -> Unit = {},
                          write: (String, CaptureScheme) -> Unit): Spinner {
        val spinner = Spinner(activity).apply {
            contentDescription = "scheme.$key"; minimumHeight = dp(48)
            background = NativeStyle.shape(activity, Color.rgb(247, 250, 255), 10)
            adapter = object : ArrayAdapter<String>(activity, android.R.layout.simple_spinner_item, labels) {
                override fun getView(position: Int, convertView: View?, parent: ViewGroup): View = choiceLabel(labels[position])
                override fun getDropDownView(position: Int, convertView: View?, parent: ViewGroup): View = choiceLabel(labels[position])
                private fun choiceLabel(value: String) = NativeStyle.text(activity, value).apply { setPadding(dp(12), dp(8), dp(12), dp(8)); minHeight = dp(48) }
            }
            setSelection(values.indexOf(selected).coerceAtLeast(0))
            onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onNothingSelected(parent: AdapterView<*>?) {}
                override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) { onChanged(values[position]) }
            }
        }
        writers.add { write(values[spinner.selectedItemPosition.coerceAtLeast(0)], it) }
        form.addView(box(label, spinner))
        return spinner
    }
    private fun check(label: String, key: String, selected: Boolean, write: (Boolean, CaptureScheme) -> Unit): CheckBox = CheckBox(activity).apply {
        text = label; textSize = 16f; setTextColor(NativeStyle.ink); minHeight = dp(48)
        buttonTintList = ColorStateList.valueOf(NativeStyle.blue); isChecked = selected
        contentDescription = "scheme.$key"; form.addView(this, LinearLayout.LayoutParams(-1, dp(48)))
        writers.add { write(isChecked, it) }
    }
    private fun addButton(caption: String, key: String, action: () -> Unit): Button = NativeStyle.button(activity, caption).apply {
        contentDescription = "scheme.$key"; setOnClickListener { action() }
        form.addView(this, LinearLayout.LayoutParams(-1, dp(48)).apply { bottomMargin = dp(12) })
    }

    private fun duration(label: String, key: String, value: Double, active: () -> Boolean = { true }, write: (Double, CaptureScheme) -> Unit): Pair<LinearLayout, EditText> {
        val field = input(format(value), key, true)
        val seek = SeekBar(activity).apply { max = 59; progress = (value.toInt() - 1).coerceIn(0, 59); contentDescription = "scheme.$key.slider"; progressTintList = ColorStateList.valueOf(NativeStyle.blue); thumbTintList = ColorStateList.valueOf(NativeStyle.blue) }
        seek.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onStartTrackingTouch(seekBar: SeekBar?) {}
            override fun onStopTrackingTouch(seekBar: SeekBar?) {}
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) { if (fromUser) field.setText((progress + 1).toString()) }
        })
        val row = NativeStyle.row(activity)
        row.addView(seek, LinearLayout.LayoutParams(0, dp(48), 1f))
        row.addView(field, LinearLayout.LayoutParams(dp(104), dp(48)))
        val wrapper = NativeStyle.column(activity).apply {
            addView(NativeStyle.text(activity, label, 14f), LinearLayout.LayoutParams(-1, dp(29))); addView(row); setPadding(0, 0, 0, dp(12))
        }
        writers.add { if (active()) write(readNumber(field, label, .001, Double.MAX_VALUE, false), it) }
        form.addView(wrapper)
        return wrapper to field
    }
    private fun experimentFields() {
        val first = duration("第一次时长（分钟）", "first_minutes", draft.firstMinutes) { value, scheme -> scheme.firstMinutes = value }
        val secondEnabled = check("二次实验", "second_enabled", draft.secondEnabled) { value, scheme -> scheme.secondEnabled = value }
        val same = check("两次使用相同时长", "same_durations", draft.sameDurations) { value, scheme -> scheme.sameDurations = value }
        val second = duration("第二次时长（分钟）", "second_minutes", draft.secondMinutes, active = { secondEnabled.isChecked && !same.isChecked }) { value, scheme -> scheme.secondMinutes = value }
        val rest = numberField("休息时长（分钟）", "rest_minutes", draft.restMinutes, minimum = 0.0, active = { secondEnabled.isChecked }) { value, scheme -> scheme.restMinutes = value }
        val restBox = rest.parent as View
        fun sync() {
            same.visibility = if (secondEnabled.isChecked) View.VISIBLE else View.GONE
            second.first.visibility = same.visibility; restBox.visibility = same.visibility
            enabled(second.first, secondEnabled.isChecked && !same.isChecked)
            if (same.isChecked && secondEnabled.isChecked) second.second.setText(first.second.text.toString())
        }
        secondEnabled.setOnCheckedChangeListener { _, _ -> sync() }; same.setOnCheckedChangeListener { _, _ -> sync() }
        first.second.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) { sync() }
            override fun afterTextChanged(s: Editable?) {}
        })
        writers.add { if (it.sameDurations) it.secondMinutes = it.firstMinutes }
        sync()
    }
    private fun testFields() {
        duration("累计有效采集时长（分钟）", "test_minutes", draft.testMinutes) { value, scheme -> scheme.testMinutes = value }
        val layouts = mutableListOf("full_screen", "9", "5", "27")
        val labels = mutableListOf("全屏随机", "9 点随机（九宫格）", "5 点随机（四角＋中心）", "27 点随机（3 行 × 9 列）")
        // Keep explicitly saved legacy schemes editable without silently
        // changing their meaning. New/reset schemes show the four new choices.
        if(draft.testLayout == "1") { layouts.add("1"); labels.add("1 点（原方案）") }
        if(draft.testLayout == "random") { layouts.add("random"); labels.add("固定随机点集（原方案）") }
        val layout = selection("测试点布局", "test_layout", layouts, labels, draft.testLayout) { value, scheme -> scheme.testLayout = value }
        val random = numberField("固定点集数量", "random_points", draft.randomPoints.toDouble(), true, 1.0, 99.0, active = { layouts[layout.selectedItemPosition] == "random" }) { value, scheme -> scheme.randomPoints = value.toInt() }
        layout.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onNothingSelected(parent: AdapterView<*>?) {}
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) { (random.parent as View).visibility = if (layouts[position] == "random") View.VISIBLE else View.GONE }
        }
        (random.parent as View).visibility = if (draft.testLayout == "random") View.VISIBLE else View.GONE
        pair(
            numberBox("单点最短时长（秒）", "fixation_min_s", draft.fixationMinS, minimum = 5.0, maximum = 300.0) { value, scheme -> scheme.fixationMinS = value },
            numberBox("单点最长时长（秒）", "fixation_max_s", draft.fixationMaxS, minimum = 5.0, maximum = 300.0) { value, scheme -> scheme.fixationMaxS = value }
        )
        numberField("箭头闪现时长（秒）", "arrow_flash_s", draft.arrowFlashS, minimum = .01, maximum = 2.9) { value, scheme -> scheme.arrowFlashS = value }
        val delay = input(draft.testResponseDelayS?.let { format(it) } ?: "", "test_response_delay_s", true)
        delay.hint = "沿用原方案时序"
        form.addView(box("箭头结束后等待（秒）", delay))
        writers.add { scheme ->
            scheme.testResponseDelayS = if(delay.text.toString().isBlank()) null
                else readNumber(delay, "箭头结束后等待时长", 0.0, Double.MAX_VALUE, false)
        }
        numberField("下一点预览时长（秒）", "next_point_preview_s", draft.nextPointPreviewS, minimum = 0.0) { value, scheme -> scheme.nextPointPreviewS = value }
        numberField("新点开始后排除时长（秒）", "test_point_exclude_start_s", draft.testPointExcludeStartS, minimum = 0.0) { value, scheme -> scheme.testPointExcludeStartS = value }
        pair(
            numberBox("箭头次数下限", "probe_min", draft.probeMin.toDouble(), true, 0.0, 10000.0) { value, scheme -> scheme.probeMin = value.toInt() },
            numberBox("箭头次数上限", "probe_max", draft.probeMax.toDouble(), true, 0.0, 10000.0) { value, scheme -> scheme.probeMax = value.toInt() }
        )
        val seed = textField("随机种子", "random_seed", draft.seedNumber().toString()) { value, scheme ->
            val number = value.toBigIntegerOrNull()
            if (number == null || number.signum() < 0 || number.bitLength() > 64) throw FieldError("随机种子请输入0–18446744073709551615之间的整数", inputs.getValue("random_seed"))
            scheme.randomSeed = number.toLong(); scheme.unsignedSeedDecimal = number.toString()
        }
        seed.inputType = InputType.TYPE_CLASS_NUMBER
        watchDisplayName(seed)
    }

    private fun watchDisplayName(field: EditText) {
        field.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                val number = inputs["random_seed"]?.text?.toString()?.toBigIntegerOrNull()
                    ?.takeIf { it.signum() >= 0 && it.bitLength() <= 64 } ?: draft.seedNumber()
                schemeHeading?.text = draft.copy(name=inputs["name"]?.text?.toString()?.trim() ?: draft.name,
                    randomSeed=number.toLong(), unsignedSeedDecimal=number.toString()).displayName(mode)
            }
            override fun afterTextChanged(s: Editable?) {}
        })
    }

    private fun backgroundFields() {
        val mode = selection("背景", "background_mode", listOf("solid", "image"), listOf("纯色背景", "图片背景"), draft.backgroundMode) { value, scheme -> scheme.backgroundMode = value }
        colorField("背景颜色", "background_color", draft.backgroundColor, onChanged = { value ->
            previewBackground = Color.parseColor(value)
            markerControls.forEach { it.setMarkerStyle(backgroundColor = previewBackground) }
        }) { value, scheme -> scheme.backgroundColor = value }
        val image = input(draft.backgroundImageUri, "background_image_uri").apply { isFocusable = false; hint = "尚未选择图片" }
        form.addView(box("背景图片", image))
        writers.add { it.backgroundImageUri = draft.backgroundImageUri }
        val row = NativeStyle.row(activity)
        row.addView(NativeStyle.button(activity, "选择图片").apply {
            contentDescription = "scheme.choose_image"
            setOnClickListener {
                try {
                    val generation = formGeneration
                    val owner = dialog
                    pickImage { path -> activity.runOnUiThread {
                        if (isCurrentForm(generation, owner) && path.isNotBlank()) { draft.backgroundImageUri = path; image.setText(path); mode.setSelection(1) }
                    } }
                } catch (cause: Exception) { showError(cause) }
            }
        }, LinearLayout.LayoutParams(0, dp(48), 1f))
        row.addView(NativeStyle.gap(activity, vertical = false))
        row.addView(NativeStyle.button(activity, "移除图片").apply {
            contentDescription = "scheme.clear_image"
            setOnClickListener { draft.backgroundImageUri = ""; image.setText(""); mode.setSelection(0) }
        }, LinearLayout.LayoutParams(0, dp(48), 1f))
        form.addView(row, LinearLayout.LayoutParams(-1, dp(48)).apply { bottomMargin = dp(12) })
    }
    private fun markerFields(fixation: Boolean) {
        val prefix = if (fixation) "fixation" else "target"
        var shape = if (fixation) draft.fixationShape else draft.targetShape
        var color = runCatching { Color.parseColor(if (fixation) draft.fixationColor else draft.targetColor) }.getOrDefault(Color.WHITE)
        var control: NativeMarkerSizeControl? = null
        selection("标记形状", "${prefix}_shape", listOf("cross", "dot", "countdown"), listOf("十字准星", "圆点", "倒计时数字"), shape,
            onChanged = { value -> shape = value; control?.setMarkerStyle(shape = shape) }) { value, scheme -> if (fixation) scheme.fixationShape = value else scheme.targetShape = value }
        colorField("标记颜色", "${prefix}_color", if (fixation) draft.fixationColor else draft.targetColor,
            onChanged = { value -> color = Color.parseColor(value); control?.setMarkerStyle(color = color) }) { value, scheme -> if (fixation) scheme.fixationColor = value else scheme.targetColor = value }
        val size = NativeMarkerSizeControl(activity, "${prefix}_size_px", if (fixation) initialSizes.fixation else initialSizes.target,
            fixation, shape, color, previewBackground)
        control = size
        markerControls.add(size)
        inputs["${prefix}_size_px"] = size.numberInput
        form.addView(NativeStyle.column(activity).apply {
            addView(NativeStyle.text(activity, "标记大小", 14f), LinearLayout.LayoutParams(-1, dp(29)))
            addView(size, LinearLayout.LayoutParams(-1, dp(96)))
            setPadding(0, 0, 0, dp(12))
        })
        writers.add { scheme ->
            val pixels = size.readSize() ?: throw FieldError("标记大小：请输入大于0的有效像素值", size.numberInput)
            if (fixation) { scheme.fixationSizePx = pixels; scheme.fixationStrokePx = MarkerSizePolicy.stroke(pixels, true) }
            else { scheme.targetSizePx = pixels; scheme.targetStrokePx = MarkerSizePolicy.stroke(pixels, false) }
            scheme.displayScale = 1.0
        }
    }
    private fun colorField(label: String, key: String, value: String, onChanged: (String) -> Unit = {}, write: (String, CaptureScheme) -> Unit) {
        var chosen = value
        val swatch = PaletteSwatchView(activity).apply {
            colorValue = runCatching { Color.parseColor(value) }.getOrDefault(Color.BLACK)
            contentDescription = "scheme.$key"
        }
        fun choose() {
            val generation = formGeneration
            val owner = dialog
            NativeColorPalette(activity, swatch.colorValue, key) { color ->
                if (isCurrentForm(generation, owner)) { chosen = PaletteColorSpace.format(color); swatch.colorValue = color; onChanged(chosen) }
            }.show()
        }
        swatch.setOnClickListener { choose() }
        val row = NativeStyle.row(activity)
        row.addView(swatch, LinearLayout.LayoutParams(0, dp(48), 1f))
        row.addView(NativeStyle.gap(activity, vertical = false))
        row.addView(NativeStyle.button(activity, "调色板").apply {
            contentDescription = "scheme.$key.choose"; setOnClickListener { choose() }
        }, LinearLayout.LayoutParams(dp(116), dp(48)))
        val wrapper = NativeStyle.column(activity).apply {
            addView(NativeStyle.text(activity, label, 14f), LinearLayout.LayoutParams(-1, dp(29))); addView(row); setPadding(0, 0, 0, dp(12))
        }
        form.addView(wrapper)
        writers.add { scheme ->
            try { Color.parseColor(chosen) } catch (_: Exception) { throw FieldError("$label：请选择有效颜色", swatch) }
            write(chosen, scheme)
        }
    }
    private fun showPreview() {
        try {
            val previewScheme = collect().also { it.validate() }
            if (previewScheme.backgroundMode == "image" && previewScheme.backgroundImageUri.isBlank()) throw FieldError("请先选择背景图片", inputs.getValue("background_image_uri"))
            val drawing = StimulusDrawing(activity, previewScheme.backgroundColor, if (previewScheme.backgroundMode == "image") previewScheme.backgroundImageUri else "")
            drawing.requireReady()
            val preview = PointPreview(activity, drawing, previewScheme)
            val generation = formGeneration
            val owner = dialog
            val panel = NativeStyle.column(activity, 24)
            val ratio = activity.resources.displayMetrics.widthPixels.toFloat() / activity.resources.displayMetrics.heightPixels
            val availableHeight = (activity.resources.displayMetrics.heightPixels - dp(210)).coerceAtLeast(dp(100))
            val width = min(min(activity.resources.displayMetrics.widthPixels - dp(104), dp(900)), (availableHeight * ratio).toInt())
            val height = (width / ratio).toInt()
            panel.addView(preview, LinearLayout.LayoutParams(width, height))
            val popup = AlertDialog.Builder(activity).setTitle("预览与标注位置").setView(panel).setNegativeButton("取消", null).setPositiveButton("使用此位置", null).create()
            popup.setOnShowListener {
                popup.window?.setBackgroundDrawable(NativeStyle.shape(activity))
                popup.window?.setLayout(width + dp(48), -2)
                popup.getButton(AlertDialog.BUTTON_NEGATIVE).apply { contentDescription = "scheme.preview.cancel"; minHeight = dp(48) }
                popup.getButton(AlertDialog.BUTTON_POSITIVE).apply {
                    contentDescription = "scheme.preview.apply"; minHeight = dp(48)
                    setOnClickListener {
                        if (isCurrentForm(generation, owner)) {
                            inputs.getValue("target_x").setText(format(preview.xValue)); inputs.getValue("target_y").setText(format(preview.yValue))
                        }
                        popup.dismiss()
                    }
                }
            }
            popup.show()
        } catch (cause: Exception) { showError(cause) }
    }
    private inner class PointPreview(context: Context, private val drawing: StimulusDrawing, private val scheme: CaptureScheme) : View(context) {
        var xValue = scheme.targetX; private set
        var yValue = scheme.targetY; private set
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        init { contentDescription = "scheme.preview.canvas"; isClickable = true; isFocusable = true }
        override fun onDraw(canvas: Canvas) {
            drawing.draw(canvas, width, height)
            val fixation = mode != "test"
            val extent = (if (fixation) scheme.fixationSizePx else scheme.targetSizePx) * scheme.displayScale.toFloat() * width / activity.resources.displayMetrics.widthPixels
            val x = (xValue * width).toFloat(); val y = (yValue * height).toFloat()
            paint.color = Color.parseColor(if (fixation) scheme.fixationColor else scheme.targetColor)
            paint.strokeWidth = (if (fixation) scheme.fixationStrokePx else scheme.targetStrokePx) * scheme.displayScale.toFloat() * width / activity.resources.displayMetrics.widthPixels
            paint.strokeCap = Paint.Cap.BUTT
            when (if (fixation) scheme.fixationShape else scheme.targetShape) {
                "dot" -> canvas.drawCircle(x, y, extent / 2, paint)
                "countdown" -> { paint.color = drawing.countdownColor(x, y, width, height); paint.textAlign = Paint.Align.CENTER; paint.textSize = extent; canvas.drawText("3", x, y - (paint.ascent() + paint.descent()) / 2, paint) }
                else -> { canvas.drawLine(x - extent / 2, y, x + extent / 2, y, paint); canvas.drawLine(x, y - extent / 2, x, y + extent / 2, paint) }
            }
        }
        override fun onTouchEvent(event: MotionEvent): Boolean {
            if (event.action == MotionEvent.ACTION_DOWN || event.action == MotionEvent.ACTION_MOVE || event.action == MotionEvent.ACTION_UP) {
                xValue = (event.x / width.coerceAtLeast(1)).toDouble().coerceIn(0.0, 1.0)
                yValue = (event.y / height.coerceAtLeast(1)).toDouble().coerceIn(0.0, 1.0)
                invalidate(); if (event.action == MotionEvent.ACTION_UP) performClick()
                return true
            }
            return super.onTouchEvent(event)
        }
        override fun performClick(): Boolean { super.performClick(); return true }
        override fun onDetachedFromWindow() { drawing.release(); super.onDetachedFromWindow() }
    }
    private fun showError(cause: Exception) {
        if (building || !::error.isInitialized) return
        error.text = cause.message ?: "方案无法保存，请检查输入"; error.visibility = View.VISIBLE
        error.announceForAccessibility(error.text)
        if (cause is FieldError) {
            (cause.field as? EditText)?.error = cause.message
            cause.field.requestFocus()
            scroll.post { val point = IntArray(2); val origin = IntArray(2); cause.field.getLocationInWindow(point); scroll.getLocationInWindow(origin); scroll.smoothScrollBy(0, point[1] - origin[1] - dp(42)) }
        }
    }
    private fun enabled(view: View, state: Boolean) {
        view.isEnabled = state; view.alpha = if (state) 1f else .5f
        if (view is ViewGroup) for (index in 0 until view.childCount) enabled(view.getChildAt(index), state)
    }
    private fun format(value: Double): String = if (value % 1.0 == 0.0) value.toLong().toString() else value.toString()

    private class CloseButton(context: Context) : View(context) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = NativeStyle.ink; strokeCap = Paint.Cap.ROUND; strokeWidth = NativeStyle.dp(context, 2).toFloat() }
        init { isClickable = true; isFocusable = true; background = RippleDrawable(ColorStateList.valueOf(0x221D62CF), NativeStyle.shape(context, NativeStyle.lightBlue, 24), null) }
        override fun onDraw(canvas: Canvas) {
            val half = NativeStyle.dp(context, 7).toFloat(); val x = width / 2f; val y = height / 2f
            canvas.drawLine(x - half, y - half, x + half, y + half, paint); canvas.drawLine(x - half, y + half, x + half, y - half, paint)
        }
        override fun onInitializeAccessibilityNodeInfo(info: AccessibilityNodeInfo) { super.onInitializeAccessibilityNodeInfo(info); info.className = Button::class.java.name }
    }
}
