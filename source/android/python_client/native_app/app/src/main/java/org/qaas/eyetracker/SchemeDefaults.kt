package org.qaas.eyetracker

/** Reset one editor draft without mutating a saved scheme or validating input. */
object SchemeDefaults {
    /** Suggestions do not insert or select a scheme until the caller saves. */
    fun nextTestSeed(existing: Iterable<CaptureScheme>): String {
        val used = existing.mapNotNull { scheme ->
            scheme.seedNumber().takeIf { it.signum() > 0 && it <= java.math.BigInteger.valueOf(9999) }?.toInt()
        }.toSet()
        return ((101..9999).firstOrNull { it !in used } ?: (1..100).firstOrNull { it !in used }
            ?: throw IllegalStateException("短种子已用完，请编辑已有方案")).toString()
    }
    fun testVariant(seedDecimal: String): CaptureScheme {
        val seed = seedDecimal.toBigIntegerOrNull()
        require(seed != null && seed.signum() > 0 && seed <= java.math.BigInteger.valueOf(9999)) { "种子请输入1–9999之间的整数" }
        return CaptureScheme.factory("test").apply {
            id = java.util.UUID.randomUUID().toString()
            randomSeed = seed.toLong(); unsignedSeedDecimal = seed.toString()
        }
    }
    fun resetDraft(mode: String, current: CaptureScheme, editedName: String = current.name): CaptureScheme {
        require(mode == "experiment" || mode == "test") { "方案类型无效" }
        return CaptureScheme.factory(mode, current.id == CaptureScheme.builtInId(mode,true)).apply {
            id = current.id
            name = editedName
        }
    }
}
