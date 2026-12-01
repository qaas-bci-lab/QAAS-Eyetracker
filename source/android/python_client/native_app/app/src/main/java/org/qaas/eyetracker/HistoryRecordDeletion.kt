package org.qaas.eyetracker

import android.content.Context
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.security.MessageDigest

/** Blocking two-phase history deletion. The caller serializes capture/export/
 * deletion, confirms the counts, and refreshes history only after success.
 * Participant configuration and separately exported ZIPs are never targets.
 */
class HistoryRecordDeletion internal constructor(
    private val roots: () -> List<ParticipantDeletionNode>,
    private val records: ParticipantRecordDeletion,
) {
    constructor(context: Context) : this(
        { (context.getExternalFilesDirs(null).filterNotNull() + context.filesDir)
            .map { ParticipantDeletionFileNode(File(it, "QAAS-Eyetracker")) } },
        ParticipantRecordDeletion(context),
    )
    internal constructor(storage: ParticipantDeletionStorage) : this({ storage.localRoots() }, ParticipantRecordDeletion(storage))

    class Plan internal constructor(
        internal val issuer: Any,
        internal val recordPath: String,
        internal val selected: Identity,
        internal val targets: List<ParticipantDeletionTarget>,
    ) {
        val localCount: Int get() = targets.count { !it.shared }
        val sharedCount: Int get() = targets.count { it.shared }
        val sessionCount: Int get() = localCount
        val mode: String get() = selected.mode
    }

    private val issuer = Any()

    fun plan(recordPath: String): Plan {
        val selectedNode = selectedRecord(recordPath)
        val metadataNode = child(selectedNode, "session.json") ?: error("所选记录的归属信息已不存在")
        val selectedMeta = metadata(metadataNode)
        val selected = identity(selectedMeta)
        check(selected.mode in listOf("experiment", "test")) { "只能删除实验或测试历史记录" }
        val person = CaptureParticipant("", selected.id, null, "", selected.personKey)
        // Reuse the audited local/SAF enumeration, ancestry, ownership and full
        // session snapshots. This does not execute its participant-wide delete.
        val all = records.plan(person, "").targets
        check(all.any { !it.shared && it.record.key == selectedNode.key }) { "所选记录已改变或不在应用记录目录中" }
        val selectedTargets = all.filter { target ->
            val actual = identity(metadata(target.metadata))
            check(actual.samePerson(selected)) { "记录身份在扫描时发生变化" }
            when {
                actual.mode != selected.mode -> false
                selected.group.isNotBlank() && actual.group == selected.group -> {
                    // A test is one acquisition. A second local test with the
                    // same UUID is ambiguous; shared export renumbering is valid.
                    if(selected.mode == "test" && !target.shared)
                        check(target.record.key == selectedNode.key) { "测试会话标识重复，不能确定所选单次记录" }
                    true
                }
                selected.group.isBlank() -> {
                    if(target.shared && actual.group.isBlank())
                        error("旧共享记录没有会话标识，无法证明是所选记录的副本；未删除任何记录")
                    !target.shared && target.record.key == selectedNode.key
                }
                else -> false
            }
        }
        if(selected.group.isBlank()) {
            val shared = selectedMeta.optJSONObject("shared_export")?.optString("storage_root", "").orEmpty()
            val acquired = selectedMeta.optJSONObject("acquisition_settings")?.optString("storage_root", "").orEmpty()
            check(!shared.startsWith("content:") && !acquired.startsWith("content:")) {
                "旧记录缺少会话标识且存在共享映射，不能安全核对全部副本；未删除任何记录"
            }
        }
        check(selectedTargets.isNotEmpty()) { "所选记录已经不存在" }
        selectedTargets.forEach(::verifyNestedSessions)
        return Plan(issuer, recordPath, selected, selectedTargets)
    }

    fun delete(plan: Plan) {
        check(plan.issuer === issuer) { "删除计划不属于此操作，请重新扫描" }
        try {
            val current = plan(plan.recordPath)
            check(current.selected == plan.selected &&
                current.targets.associate { it.node.key to it.snapshot } == plan.targets.associate { it.node.key to it.snapshot }) {
                "所选记录或文件已变化，请重新扫描后确认"
            }
        } catch(error: Exception) {
            throw IllegalStateException("删除前检查失败，尚未删除任何记录：${error.message}", error)
        }
        try {
            // Shared copies first. Keep local ownership/recovery information
            // until every known shared copy has been removed successfully.
            plan.targets.sortedBy { if(it.shared) 0 else 1 }.forEach(::deleteTarget)
        } catch(error: Exception) {
            throw IllegalStateException("删除未全部完成，部分记录可能已删除；人员和其他历史记录已保留，请重新扫描后重试：${error.message}", error)
        }
    }

    private fun selectedRecord(path: String): ParticipantDeletionNode {
        val file = File(path)
        require(file.isAbsolute && file.toPath() == file.toPath().normalize()) { "历史记录路径无效" }
        val root = roots().distinctBy { it.key }.singleOrNull { node ->
            node.key.startsWith("file:") && file.toPath().startsWith(File(node.key.removePrefix("file:")).toPath())
        } ?: error("只能删除应用自有目录中的历史记录")
        root.verify()
        val relative = File(root.key.removePrefix("file:")).toPath().relativize(file.toPath())
        check(relative.nameCount == 3 && relative.last().toString() == "record") { "不能删除人员目录、根目录或任意子目录" }
        var node = root
        for(part in relative) node = child(node, part.toString()) ?: error("所选历史记录已不存在")
        node.verify()
        check(node.directory && node.key == "file:" + file.canonicalPath) { "所选记录路径存在链接或越界" }
        return node
    }

    private fun verifyNestedSessions(target: ParticipantDeletionTarget) {
        val primary = identity(metadata(target.metadata))
        val visited = mutableSetOf<String>()
        fun walk(node: ParticipantDeletionNode, relative: String, depth: Int) {
            check(depth <= 24 && visited.size < 100_000 && visited.add(node.key)) { "会话目录循环或过大" }
            node.verify()
            check(node.key in target.snapshot) { "扫描期间出现新文件" }
            if(node.directory) node.children().forEach { walk(it, if(relative.isEmpty()) it.name else "$relative/${it.name}", depth + 1) }
            else if(node.name == "session.json") {
                val actual = identity(metadata(node))
                val post = relative == "record/post_calibration/session.json" && primary.mode == "experiment" &&
                    actual.mode == "calibration" && actual.role == "post"
                check(actual.samePerson(primary) && actual.group == primary.group &&
                    (actual.mode == primary.mode || post) &&
                    (primary.mode != "experiment" || actual.segment == primary.segment)) {
                    "会话容器含有其他人员或其他次采集，不能整目录删除"
                }
            }
        }
        walk(target.node, "", 0)
        check(visited == target.snapshot.keys) { "扫描期间会话文件已变化" }
    }

    private fun deleteTarget(target: ParticipantDeletionTarget) {
        val nodes = mutableListOf<ParticipantDeletionNode>()
        val visited = mutableSetOf<String>()
        fun walk(node: ParticipantDeletionNode, depth: Int) {
            check(depth <= 24 && nodes.size < 100_000 && visited.add(node.key)) { "删除目录循环或过大，已停止" }
            node.verify()
            val expected = target.snapshot[node.key] ?: error("删除期间出现新文件，已停止")
            check(node.name == expected.name && node.directory == expected.directory &&
                node.length == expected.length && node.modified == expected.modified) { "删除前文件已变化，已停止" }
            if(expected.metadataHash != null) check(sha(bytes(node)) == expected.metadataHash) { "删除前记录信息已变化" }
            nodes.add(node)
            if(expected.directory) node.children().forEach { walk(it, depth + 1) }
        }
        walk(target.node, 0)
        check(nodes.size == target.snapshot.size) { "会话文件已变化，已停止" }
        fun remove(node: ParticipantDeletionNode) {
            val expected = target.snapshot.getValue(node.key)
            node.verify()
            check(node.exists && node.writable && node.deletable) { "无法删除：${expected.name}" }
            if(expected.directory) check(node.children().isEmpty()) { "目录仍有未核对文件，已停止" }
            else {
                check(node.name == expected.name && node.length == expected.length && node.modified == expected.modified) { "文件已变化，已停止" }
                if(expected.metadataHash != null) check(sha(bytes(node)) == expected.metadataHash) { "记录信息已变化，已停止" }
            }
            check(node.delete()) { "删除失败：${expected.name}" }
        }
        // Classify immutable snapshots before any mutation. In particular, do
        // not query a SAF document's live attributes after delete succeeds.
        val files = nodes.filter { !target.snapshot.getValue(it.key).directory && it.key != target.metadata.key }
        val ordinary = files.filter { target.snapshot.getValue(it.key).name !in setOf("session.json", "manifest.json") }
        val manifests = files.filter { target.snapshot.getValue(it.key).name == "manifest.json" }
        val sessions = files.filter { target.snapshot.getValue(it.key).name == "session.json" }
        val directories = nodes.asReversed().filter { target.snapshot.getValue(it.key).directory && it.key !in setOf(target.node.key, target.record.key) }
        ordinary.forEach(::remove); manifests.forEach(::remove); sessions.forEach(::remove); directories.forEach(::remove)
        remove(target.metadata); remove(target.record); remove(target.node)
    }

    internal data class Identity(val id: String, val personKey: String, val mode: String, val group: String,
                                 val segment: Int, val role: String) {
        fun samePerson(other: Identity): Boolean = if(personKey.isNotBlank() || other.personKey.isNotBlank())
            personKey.isNotBlank() && personKey == other.personKey else id == other.id
    }

    companion object {
        private fun child(node: ParticipantDeletionNode, name: String): ParticipantDeletionNode? {
            node.verify(); check(node.directory && node.readable) { "记录目录不可读取" }
            val children = node.children()
            check(children.size <= 100_000 && children.map { it.key }.toSet().size == children.size) { "记录目录重复或过大" }
            return children.filter { it.name == name }.also { check(it.size <= 1) { "记录目录有同名文件" } }.singleOrNull()
        }
        private fun bytes(node: ParticipantDeletionNode): ByteArray {
            node.verify()
            check(!node.directory && node.readable && node.length in 0..64L * 1024 * 1024) { "记录信息不可读取或过大" }
            return node.open().use { input ->
                val out = ByteArrayOutputStream(); val buffer = ByteArray(16 * 1024)
                while(true) { val n = input.read(buffer); if(n < 0) break
                    check(out.size().toLong() + n <= 64L * 1024 * 1024) { "记录信息过大" }; out.write(buffer, 0, n) }
                out.toByteArray()
            }
        }
        private fun metadata(node: ParticipantDeletionNode) = JSONObject(bytes(node).toString(Charsets.UTF_8).removePrefix("\uFEFF"))
        private fun sha(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it.toInt() and 255) }
        private fun value(json: JSONObject, key: String): String = if(!json.has(key) || json.isNull(key)) "" else {
            val value = json.get(key); check(value is String || value is Number) { "记录身份字段无效：$key" }; value.toString()
        }
        private fun aliases(json: JSONObject, a: String, b: String): String {
            val first = value(json, a); val second = value(json, b)
            check(first.isBlank() || second.isBlank() || first == second) { "记录身份或会话标识冲突，不能删除" }
            return first.ifBlank { second }
        }
        private fun identity(meta: JSONObject): Identity {
            val person = meta.optJSONObject("participant") ?: error("记录没有人员归属信息")
            val id = aliases(person, "participant_id", "id"); check(id.isNotBlank()) { "记录没有人员编号" }
            val mode = value(meta, "mode")
            val group = aliases(meta, if(mode == "test") "test_session_id" else "experiment_session_id", "session_group_id")
            return Identity(id, aliases(person, "person_key", "personKey"), mode, group,
                meta.optInt("segment_index", 0), value(meta, "calibration_role"))
        }
    }
}
