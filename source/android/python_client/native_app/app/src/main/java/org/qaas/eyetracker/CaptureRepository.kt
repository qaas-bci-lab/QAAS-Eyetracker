package org.qaas.eyetracker

import android.content.Context
import android.util.AtomicFile
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID

data class CaptureState(
    var settings: CaptureSettings = CaptureSettings(),
    val people: MutableList<CaptureParticipant> = mutableListOf(),
    val experimentSchemes: MutableList<CaptureScheme> = CaptureScheme.builtIns(),
    val testSchemes: MutableList<CaptureScheme> = CaptureScheme.builtIns("test"),
    val selectedSchemeIds: MutableMap<String,String> = mutableMapOf("experiment" to CaptureScheme.builtInId(), "test" to CaptureScheme.builtInId("test")),
    var selectedParticipantId: String = "", var mode: String = "experiment",
    private val source: JSONObject = JSONObject(), var schemeDefaultsVersion: Int = SCHEME_DEFAULTS_VERSION,
    var testLayoutDefaultsVersion: Int = TEST_LAYOUT_DEFAULTS_VERSION,
    var testTimingDefaultsVersion: Int = TEST_TIMING_DEFAULTS_VERSION,
    var builtInSchemeDefaultsVersion: Int = BUILTIN_SCHEME_DEFAULTS_VERSION
) {
    fun schemesForMode(mode: String = this.mode): MutableList<CaptureScheme> = if(mode=="test") testSchemes else experimentSchemes
    fun schemeForMode(mode: String = this.mode): CaptureScheme = schemesForMode(mode).let { schemes ->
        schemes.firstOrNull { it.id == selectedSchemeIds[mode] } ?: schemes.first()
    }
    fun toJson(): JSONObject {
        fun array(values: List<CaptureScheme>) = JSONArray().also { out -> values.forEach { out.put(it.toJson()) } }
        return CaptureJson.apply(source, "native_schema_version" to 1, "scheme_defaults_version" to schemeDefaultsVersion,
            "test_layout_defaults_version" to testLayoutDefaultsVersion,
            "test_timing_defaults_version" to testTimingDefaultsVersion,
            "builtin_scheme_defaults_version" to builtInSchemeDefaultsVersion, "settings" to settings.toJson(),
            "participants" to JSONArray().also { out -> people.forEach { out.put(it.toJson()) } },
            "experiment_schemes" to array(experimentSchemes), "test_schemes" to array(testSchemes),
            "selected_schemes" to JSONObject().also { out -> selectedSchemeIds.forEach { (k,v) -> out.put(k,v) } },
            "selected_participant_id" to selectedParticipantId, "mode" to mode)
    }
    companion object {
        const val SCHEME_DEFAULTS_VERSION = 1
        const val TEST_LAYOUT_DEFAULTS_VERSION = 1
        const val TEST_TIMING_DEFAULTS_VERSION = 1
        const val BUILTIN_SCHEME_DEFAULTS_VERSION = 1
        fun fromJson(value: JSONObject): CaptureState {
            fun schemes(mode:String):MutableList<CaptureScheme> {
                val key = "${mode}_schemes"
                val values = value.optJSONArray(key) ?: value.optJSONArray("schemes") ?: JSONArray()
                val ids=mutableSetOf<String>()
                return mutableListOf<CaptureScheme>().also { result ->
                    for(i in 0 until values.length()) {
                        val scheme=CaptureScheme.fromJson(values.getJSONObject(i),mode)
                        if(scheme.id.isBlank() || !ids.add(scheme.id)){scheme.id=UUID.randomUUID().toString();ids.add(scheme.id)}
                        result.add(scheme)
                    }
                    if(result.isEmpty())result.add(CaptureScheme.factory(mode))
                }
            }
            val people=mutableListOf<CaptureParticipant>()
            val persons=value.optJSONArray("participants") ?: JSONArray()
            for(i in 0 until persons.length())people.add(CaptureParticipant.fromJson(persons.getJSONObject(i)))
            val experiment=schemes("experiment");val tests=schemes("test")
            val savedLayoutVersion=value.optInt("test_layout_defaults_version",0)
            if(savedLayoutVersion<TEST_LAYOUT_DEFAULTS_VERSION) {
                // Upgrade the built-in default once, leaving named custom
                // schemes and all historical recording metadata untouched.
                tests.filter { it.id == "default-test" }.forEach { it.testLayout="full_screen" }
            }
            val savedDefaultsVersion=value.optInt("scheme_defaults_version",0)
            if(savedDefaultsVersion<SCHEME_DEFAULTS_VERSION) {
                // Old releases reset every plan here. Keep custom plans intact
                // when upgrading directly now that defaults are separate presets.
                for(scheme in (experiment+tests).filter { CaptureScheme.isLegacyBuiltIn(it.id) }) {
                    scheme.backgroundMode="solid";scheme.backgroundColor="#000000"
                    scheme.targetColor="#FFFFFF";scheme.fixationColor="#FFFFFF"
                }
                tests.filter { CaptureScheme.isLegacyBuiltIn(it.id) }.forEach{scheme->
                    scheme.testMinutes=5.0
                    if((scheme.probeMin!=0 || scheme.probeMax!=0) && scheme.fixationMaxS.isFinite() && scheme.fixationMaxS>0) {
                        val points=if(scheme.testLayout=="random")scheme.randomPoints else scheme.testLayout.toIntOrNull() ?: 5
                        val required=kotlin.math.ceil(300.0/scheme.fixationMaxS).toInt()
                        scheme.probeMax=maxOf(scheme.probeMax,scheme.probeMin,points,required)
                    }
                }
            }
            val savedTimingVersion=value.optInt("test_timing_defaults_version",0)
            if(savedTimingVersion<TEST_TIMING_DEFAULTS_VERSION) {
                // Only the built-in default adopts the requested new timing
                // and short seed. Saved custom plans and recordings keep theirs.
                tests.filter { it.id == "default-test" }.forEach { scheme ->
                    scheme.arrowFlashS=.15;scheme.testResponseDelayS=1.0
                    val seed=scheme.seedNumber()
                    if(seed.signum()<=0 || seed>java.math.BigInteger.valueOf(9999)) {
                        scheme.randomSeed=101L;scheme.unsignedSeedDecimal="101"
                    }
                    if(scheme.testPointExcludeStartS>=scheme.minimumTestWindowS())scheme.testPointExcludeStartS=0.0
                    val maximum=scheme.maximumTestWindowS()-scheme.testPointExcludeStartS
                    if(scheme.probeMin>0 && maximum.isFinite() && maximum>0) {
                        val positions=when(scheme.testLayout){"full_screen"->1;"random"->scheme.randomPoints;else->scheme.testLayout.toIntOrNull() ?: 1}
                        val required=kotlin.math.ceil(scheme.testMinutes*60/maximum-1e-10).toInt()
                        scheme.probeMax=maxOf(scheme.probeMax,scheme.probeMin,positions,required)
                    }
                }
            }
            val savedBuiltInVersion=value.optInt("builtin_scheme_defaults_version",0)
            val migrateBuiltIns=savedBuiltInVersion<BUILTIN_SCHEME_DEFAULTS_VERSION
            if(migrateBuiltIns) {
                for((mode,list) in listOf("experiment" to experiment,"test" to tests)) {
                    // Clone the previous built-in so calibrated sizes and flow
                    // parameters survive. UUID user plans and seed variants stay
                    // byte-equivalent after the normal JSON field normalization.
                    val previous=list.firstOrNull { CaptureScheme.isLegacyBuiltIn(it.id) }
                        ?: list.firstOrNull { CaptureScheme.isBuiltIn(mode,it.id) }
                        ?: CaptureScheme.factory(mode)
                    val defaults=listOf(false,true).map { dark ->
                        CaptureScheme.fromJson(previous.toJson(),mode).apply {
                            id=CaptureScheme.builtInId(mode,dark)
                            name=if(dark)"默认方案-黑" else "默认方案-白"
                            backgroundMode="solid";backgroundColor=if(dark)"#000000" else "#FFFFFF"
                            targetColor=if(dark)"#FFFFFF" else "#000000";fixationColor=targetColor
                            if(mode=="test") {
                                testMinutes=5.0;arrowFlashS=.15;testResponseDelayS=1.0
                                randomSeed=101L;unsignedSeedDecimal="101"
                                if(testPointExcludeStartS>=minimumTestWindowS())testPointExcludeStartS=0.0
                                val maximum=maximumTestWindowS()-testPointExcludeStartS
                                if(probeMin>0 && maximum.isFinite() && maximum>0) {
                                    val points=when(testLayout){"full_screen"->1;"random"->randomPoints;else->testLayout.toIntOrNull() ?: 1}
                                    val required=kotlin.math.ceil(testMinutes*60/maximum-1e-10).toInt()
                                    probeMax=maxOf(probeMax,probeMin,points,required)
                                }
                            }
                        }
                    }
                    list.removeAll { CaptureScheme.isLegacyBuiltIn(it.id) || CaptureScheme.isBuiltIn(mode,it.id) }
                    list.addAll(0,defaults)
                }
            }
            val selected=value.optJSONObject("selected_schemes") ?: JSONObject()
            val selections=mutableMapOf<String,String>()
            for((mode,list)in listOf("experiment" to experiment,"test" to tests)) {
                val id=selected.optString(mode,value.optString("selected_scheme",list.first().id))
                selections[mode]=if(migrateBuiltIns && (CaptureScheme.isLegacyBuiltIn(id) || CaptureScheme.isBuiltIn(mode,id)))
                    CaptureScheme.builtInId(mode) else list.firstOrNull{it.id==id}?.id ?: list.first().id
            }
            return CaptureState(CaptureSettings.fromJson(value.optJSONObject("settings") ?: JSONObject()),people,experiment,tests,selections,
                value.optString("selected_participant_id",""),value.optString("mode","experiment").takeIf{it in listOf("experiment","test")} ?: "experiment", CaptureJson.copy(value),
                maxOf(savedDefaultsVersion,SCHEME_DEFAULTS_VERSION), maxOf(savedLayoutVersion,TEST_LAYOUT_DEFAULTS_VERSION),
                maxOf(savedTimingVersion,TEST_TIMING_DEFAULTS_VERSION),maxOf(savedBuiltInVersion,BUILTIN_SCHEME_DEFAULTS_VERSION))
        }
    }
}

/** Configuration only. Recording folders and migration sources are never edited. */
class CaptureRepository(private val context: Context) {
    private val file=File(context.filesDir,"native_state/state.json")
    private val atomic=AtomicFile(file)
    var migrationSource: String = ""; private set
    private var loadFailed=false

    @Synchronized fun load(): CaptureState {
        loadFailed=false
        if(file.exists() || File(file.path+".bak").exists()) {
            try {
                val original=parseDocument(atomic.openRead().use{it.readBytes().toString(Charsets.UTF_8)})
                val state=CaptureState.fromJson(original)
                if(original.optInt("scheme_defaults_version",0)<CaptureState.SCHEME_DEFAULTS_VERSION ||
                    original.optInt("test_layout_defaults_version",0)<CaptureState.TEST_LAYOUT_DEFAULTS_VERSION ||
                    original.optInt("test_timing_defaults_version",0)<CaptureState.TEST_TIMING_DEFAULTS_VERSION ||
                    original.optInt("builtin_scheme_defaults_version",0)<CaptureState.BUILTIN_SCHEME_DEFAULTS_VERSION)save(state)
                return state
            }
            catch(error:Exception){loadFailed=true;throw IllegalStateException("已保存配置无法读取，原文件已保留，请勿清空应用数据",error)}
        }
        val python=File(context.filesDir,"python_state/development.json")
        if(python.isFile) {
            try {
                val state=parse(python.readText(Charsets.UTF_8));migrationSource=python.path
                save(state);return state
            } catch(error:Exception){loadFailed=true;throw IllegalStateException("原有人员和方案配置无法迁移，来源文件已保留",error)}
        }
        val preferences=context.getSharedPreferences("qaas_capture",Context.MODE_PRIVATE)
        val hasLegacy=preferences.contains("people") || preferences.contains("settings") || preferences.contains("scheme")
        if(hasLegacy) {
            try {
                val legacy=JSONObject().put("participants",JSONArray(preferences.getString("people","[]")))
                    .put("settings",CaptureJson.parse(preferences.getString("settings","{}") ?: "{}"))
                val original=CaptureJson.parse(preferences.getString("scheme","{}") ?: "{}")
                legacy.put("experiment_schemes",JSONArray().put(CaptureJson.copy(original).put("id","legacy-experiment")))
                    .put("test_schemes",JSONArray().put(CaptureJson.copy(original).put("id","legacy-test")))
                val state=CaptureState.fromJson(legacy);migrationSource="SharedPreferences:qaas_capture"
                save(state);return state
            } catch(error:Exception){loadFailed=true;throw IllegalStateException("旧版本配置无法迁移，原设置已保留",error)}
        }
        return CaptureState().also{save(it)}
    }
    private fun parseDocument(text:String):JSONObject {
        require(text.length<=32*1024*1024){"配置文件过大"}
        return CaptureJson.parse(text)
    }
    private fun parse(text:String):CaptureState = CaptureState.fromJson(parseDocument(text))
    @Synchronized fun save(state:CaptureState) {
        check(!loadFailed){"原配置读取失败，已阻止用空白配置覆盖"}
        require(state.mode in listOf("experiment","test")) {"模式无效"}
        require(state.experimentSchemes.isNotEmpty() && state.testSchemes.isNotEmpty()) {"每种模式至少保留一个方案"}
        val data=state.toJson().toString().toByteArray(Charsets.UTF_8)
        parse(data.toString(Charsets.UTF_8))
        file.parentFile?.mkdirs()
        val stream=atomic.startWrite()
        try {stream.write(data);atomic.finishWrite(stream)}
        catch(error:Throwable){atomic.failWrite(stream);throw error}
    }
}
