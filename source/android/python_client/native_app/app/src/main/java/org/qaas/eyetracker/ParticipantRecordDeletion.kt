package org.qaas.eyetracker

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.nio.file.Files
import java.nio.file.LinkOption
import java.security.MessageDigest

/** Blocking, two-phase deletion. The caller serializes it with capture/export,
 * displays Plan counts for irreversible confirmation, and removes configuration
 * only after delete returns successfully. No participant state is written here.
 */
class ParticipantRecordDeletion internal constructor(private val storage: ParticipantDeletionStorage) {
    constructor(context: Context) : this(AndroidParticipantDeletionStorage(context.applicationContext))

    class Plan internal constructor(
        internal val issuer: Any,
        internal val participant: CaptureParticipant,
        internal val targets: List<ParticipantDeletionTarget>,
        internal val currentStorageRoot: String,
    ) {
        val localCount: Int get() = targets.count { !it.shared }
        val sharedCount: Int get() = targets.count { it.shared }
    }

    private val issuer = Any()

    fun plan(participant: CaptureParticipant, currentStorageRoot: String): Plan {
        require(participant.id.isNotBlank()) { "人员编号为空，不能核对记录归属" }
        val person = participant.copy()
        val targets = linkedMapOf<String, ParticipantDeletionTarget>()
        val sharedUris = linkedSetOf<String>()
        if(currentStorageRoot.isNotBlank()) {
            require(currentStorageRoot.startsWith("content:")) { "共享保存位置不是已授权目录，无法完整删除记录" }
            sharedUris.add(currentStorageRoot)
        }
        sharedUris.addAll(storage.persistedTreeUris())
        var scannedNodes = 0
        fun children(node: ParticipantDeletionNode): List<ParticipantDeletionNode> {
            node.verify()
            check(node.directory && node.readable) { "无法读取记录目录：${node.name}" }
            val result = node.children()
            scannedNodes += result.size
            check(scannedNodes <= MAX_NODES) { "记录目录过大，已停止扫描；尚未删除任何记录" }
            check(result.map { it.key }.toSet().size == result.size) { "记录目录存在重复或循环文档" }
            return result
        }
        fun find(node: ParticipantDeletionNode, name: String): ParticipantDeletionNode? {
            val matches = children(node).filter { it.name == name }
            check(matches.size <= 1) { "目录存在同名文件：$name" }
            return matches.singleOrNull()
        }
        fun inspect(container: ParticipantDeletionNode, root: ParticipantDeletionNode, shared: Boolean, direct: Boolean): Boolean {
            val record = find(container, "record") ?: return false
            if(!record.directory) return false
            val metadataNode = find(record, "session.json")
            if(metadataNode==null) {
                // A previous attempt may have deleted the last ownership file
                // but failed to remove its now-empty record directory. Ignore
                // only this exact empty shell; never delete an unowned folder.
                val siblings=children(container)
                if(children(record).isEmpty() && siblings.size==1 && siblings.single().key==record.key)return true
                error("发现缺少记录信息的非空采集目录，无法确认归属，未删除：${container.name}")
            }
            val metadata = readMetadata(metadataNode)
            val owner = ParticipantDeletionOwner.from(metadata)
            if(!owner.matches(person)) return true
            check(container.key != root.key) { "待删会话与授权根目录重合，不能自动删除" }
            check(!direct) {
                "记录不符合人员／会话目录层级，可能与人员根重合，不能自动删除：${container.name}"
            }
            if(!shared) {
                val mapping = metadata.optJSONObject("shared_export")
                listOf(mapping?.optString("storage_root"),
                    metadata.optJSONObject("acquisition_settings")?.optString("storage_root"))
                    .filterNotNull().filter { it.startsWith("content:") }.forEach { sharedUris.add(it) }
            }
            val target = ParticipantDeletionTarget(container, record, metadataNode, root, owner, shared,
                snapshot(container, metadataNode, owner, person))
            val previous = targets[container.key]
            if(previous == null) targets[container.key] = target
            else check(previous.shared == shared && previous.snapshot == target.snapshot) { "记录位置发生冲突，请重新扫描" }
            return true
        }
        // Known layout only: root/person/session/record. Never infer a session
        // layer from its name or recurse through arbitrary storage.
        fun scanLayout(root: ParticipantDeletionNode, shared: Boolean, wrappers: Boolean = true) {
            root.verify()
            check(root.directory && root.readable && root.writable) { "记录根目录不可读写：${root.name}" }
            if(inspect(root, root, shared, true)) return
            for(first in children(root).filter { it.directory }) {
                if(wrappers && first.name in setOf("QAAS-Eyetracker", "QAAS_NATIVE_EXPORT")) {
                    scanLayout(first, shared, false);continue
                }
                if(inspect(first, root, shared, true)) continue
                for(second in children(first).filter { it.directory }) inspect(second, root, shared, false)
            }
        }
        storage.localRoots().distinctBy { it.key }.forEach { root ->
            if(root.exists) scanLayout(root, false)
        }
        // Every known or granted root must be accessible before a plan can be
        // confirmed. A revoked tree must not be silently treated as empty.
        val visitedRoots = mutableSetOf<String>()
        for(uri in sharedUris.toList()) {
            val root = storage.sharedRoot(uri)
            check(root.exists && root.directory && root.readable && root.writable) {
                "共享目录授权失效或无法访问，请恢复授权后再删除；尚未删除任何记录"
            }
            if(visitedRoots.add(root.key)) scanLayout(root, true)
        }
        // A nested grant can expose the same physical container a second time.
        // Keep only its enclosing verified target, never issue duplicate deletes.
        val values = targets.values.toList()
        val unique = values.filter { target -> values.none { other ->
            other !== target && target.node.key in other.snapshot.keys
        } }
        return Plan(issuer, person, unique, currentStorageRoot)
    }

    fun delete(plan: Plan) {
        check(plan.issuer === issuer) { "删除计划不属于此操作，请重新扫描" }
        try {
            // Complete all ownership/hash/tree/permission checks before the first
            // mutation. Failure here is guaranteed to leave every record intact.
            val current=this.plan(plan.participant,plan.currentStorageRoot)
            check(current.targets.map{it.node.key}.toSet()==plan.targets.map{it.node.key}.toSet()) {
                "记录份数或位置发生变化，请重新扫描后确认删除"
            }
            plan.targets.forEach { target ->
                check(snapshot(target.node, target.metadata, target.owner, plan.participant) == target.snapshot) {
                    "记录已变化，请重新扫描后确认删除"
                }
                target.root.verify()
                check(target.root.exists && target.root.readable && target.root.writable) { "保存目录授权已失效" }
            }
        } catch(error: Exception) {
            throw IllegalStateException("删除前检查失败，尚未删除任何记录：${error.message}", error)
        }
        try {
            // Preserve local recovery information until every shared copy has
            // been removed. Each owner session.json remains the last data file.
            plan.targets.sortedBy { if(it.shared) 0 else 1 }.forEach(::deleteTarget)
        } catch(error: Exception) {
            throw IllegalStateException("删除未全部完成，部分记录可能已删除；人员配置已保留，请重新扫描后重试：${error.message}", error)
        }
    }

    private fun snapshot(node: ParticipantDeletionNode, ownerMetadata: ParticipantDeletionNode,
                         expected: ParticipantDeletionOwner, participant: CaptureParticipant): Map<String, ParticipantDeletionStamp> {
        val result = linkedMapOf<String, ParticipantDeletionStamp>()
        val expectedClaim = expected.claimName()
        fun walk(current: ParticipantDeletionNode, depth: Int, relative: String) {
            check(depth <= 24 && result.size < MAX_NODES) { "会话目录过深或文件过多，不能安全删除" }
            current.verify()
            check(current.exists && current.readable && current.writable && current.deletable) { "会话文件不可读写或不允许删除：${current.name}" }
            check(!result.containsKey(current.key)) { "会话目录存在文档循环或重复链接" }
            val hash = if(!current.directory && current.name in setOf("session.json", "manifest.json")) sha(readBounded(current)) else null
            result[current.key] = ParticipantDeletionStamp(current.name, current.directory, current.length, current.modified, hash)
            if(current.directory) {
                val children = current.children()
                check(children.map { it.key }.toSet().size == children.size) { "会话目录存在重复文档" }
                children.forEach { walk(it, depth + 1, if(relative.isEmpty())it.name else "$relative/${it.name}") }
            } else if(current.name == "session.json") {
                val actual = ParticipantDeletionOwner.from(readMetadata(current))
                val post=relative=="record/post_calibration/session.json" && expected.mode=="experiment" &&
                    actual.mode=="calibration" && actual.calibrationRole=="post" &&
                    expected.group.isNotBlank() && actual.group==expected.group &&
                    expected.segment>0 && actual.segment==expected.segment
                check(actual.matches(participant) && (expected.sameSession(actual) || post)) {
                    "会话容器中混有其他人员或其他会话，不能整目录删除"
                }
            } else if(current.name.startsWith(".qaas_export_") && expectedClaim != null) {
                check(current.name == expectedClaim) { "共享目录中存在其他会话标识，不能删除" }
            }
        }
        walk(node, 0, "")
        check(ownerMetadata.key in result) { "会话归属信息已经消失" }
        check(ParticipantDeletionOwner.from(readMetadata(ownerMetadata)).let { it.matches(participant) && expected.sameSession(it) }) {
            "会话归属已经改变"
        }
        return result
    }

    private fun deleteTarget(target: ParticipantDeletionTarget) {
        val nodes = mutableListOf<ParticipantDeletionNode>()
        val visited=mutableSetOf<String>()
        fun walk(node: ParticipantDeletionNode,depth:Int) {
            check(depth<=24 && nodes.size<MAX_NODES && visited.add(node.key)) { "删除目录出现循环、重复或过深节点，已停止" }
            node.verify()
            check(node.key in target.snapshot) { "删除过程中出现新文件，已停止" }
            val expected=target.snapshot.getValue(node.key)
            check(node.name==expected.name && node.directory==expected.directory &&
                node.length==expected.length && node.modified==expected.modified) { "删除前文件再次发生变化，已停止" }
            if(expected.metadataHash!=null)check(sha(readBounded(node))==expected.metadataHash) { "删除前记录信息再次变化，已停止" }
            nodes.add(node)
            if(node.directory)node.children().forEach{walk(it,depth+1)}
        }
        walk(target.node,0)
        check(nodes.size == target.snapshot.size) { "会话文件发生变化，已停止删除" }
        fun remove(node: ParticipantDeletionNode) {
            node.verify()
            check(node.exists && node.writable && node.deletable) { "无法删除：${node.name}" }
            if(node.directory)check(node.children().isEmpty()) { "目录仍含未核对文件，已停止删除" }
            else {
                val expected=target.snapshot.getValue(node.key)
                check(node.name==expected.name && node.length==expected.length && node.modified==expected.modified) { "文件已变化，已停止删除" }
                if(expected.metadataHash!=null)check(sha(readBounded(node))==expected.metadataHash) { "记录信息已变化，已停止删除" }
            }
            check(node.delete()) { "删除失败：${node.name}" }
        }
        // Freeze every phase before the first mutation. A SAF provider may
        // reject even a name/type query on a document after delete succeeds.
        // Never classify a previously deleted live node in a later phase.
        val files = nodes.filter { !target.snapshot.getValue(it.key).directory && it.key != target.metadata.key }
        val ordinaryFiles = files.filter { target.snapshot.getValue(it.key).name !in setOf("session.json", "manifest.json") }
        val manifestFiles = files.filter { target.snapshot.getValue(it.key).name == "manifest.json" }
        val sessionFiles = files.filter { target.snapshot.getValue(it.key).name == "session.json" }
        val directories = nodes.asReversed().filter {
            target.snapshot.getValue(it.key).directory && it.key !in setOf(target.node.key, target.record.key)
        }
        ordinaryFiles.forEach(::remove)
        manifestFiles.forEach(::remove)
        sessionFiles.forEach(::remove)
        // Empty all other directories before deleting the primary ownership file.
        directories.forEach(::remove)
        check(sha(readBounded(target.metadata)) == target.snapshot.getValue(target.metadata.key).metadataHash) {
            "会话归属信息变化，已停止删除"
        }
        remove(target.metadata)
        remove(target.record)
        remove(target.node)
    }

    companion object {
        private const val MAX_NODES = 100_000
        private const val MAX_METADATA = 64 * 1024 * 1024
        private fun sha(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it.toInt() and 255) }
        private fun readBounded(node: ParticipantDeletionNode): ByteArray {
            check(!node.directory && node.readable && node.length <= MAX_METADATA) { "记录信息无法读取或过大：${node.name}" }
            return node.open().use { input ->
                val output=ByteArrayOutputStream();val buffer=ByteArray(16*1024)
                while(true) {
                    val count=input.read(buffer);if(count<0)break
                    check(output.size().toLong()+count<=MAX_METADATA) { "记录信息过大" }
                    output.write(buffer,0,count)
                }
                output.toByteArray()
            }
        }
        private fun readMetadata(node: ParticipantDeletionNode): JSONObject = try {
            JSONObject(readBounded(node).toString(Charsets.UTF_8).removePrefix("\uFEFF"))
        } catch(error: Exception) {
            throw IllegalStateException("记录信息损坏，不能证明归属，未删除：${node.name}", error)
        }
    }
}

internal data class ParticipantDeletionStamp(val name: String, val directory: Boolean, val length: Long,
                                            val modified: Long, val metadataHash: String?)
internal data class ParticipantDeletionTarget(val node: ParticipantDeletionNode, val record: ParticipantDeletionNode,
    val metadata: ParticipantDeletionNode, val root: ParticipantDeletionNode, val owner: ParticipantDeletionOwner,
    val shared: Boolean, val snapshot: Map<String,ParticipantDeletionStamp>)

internal data class ParticipantDeletionOwner(val id: String, val personKey: String, val mode: String,
                                           val group: String, val segment: Int, val calibrationRole: String = "") {
    fun matches(person: CaptureParticipant): Boolean =
        if(person.personKey.isNotBlank() || personKey.isNotBlank())
            person.personKey.isNotBlank() && personKey.isNotBlank() && person.personKey==personKey else id==person.id
    fun sameSession(other: ParticipantDeletionOwner): Boolean {
        if(mode.isNotBlank() && other.mode.isNotBlank() && mode!=other.mode)return false
        if(group.isNotBlank() && other.group.isNotBlank() && group!=other.group)return false
        return mode!="experiment" || other.mode!="experiment" || segment<=0 || other.segment<=0 || segment==other.segment
    }
    fun claimName(): String? {
        if(group.isBlank() || mode !in listOf("experiment","test"))return null
        val index=if(mode=="test")1 else segment.takeIf{it>0} ?: return null
        val hash=MessageDigest.getInstance("SHA-256").digest("$mode|$group|$index".toByteArray(Charsets.UTF_8))
            .joinToString(""){"%02x".format(it.toInt() and 255)}
        return ".qaas_export_$hash.txt"
    }
    companion object {
        private fun scalar(json:JSONObject,key:String):String {
            val value=if(json.has(key) && !json.isNull(key))json.get(key) else null
            return if(value is String || value is Number)value.toString() else ""
        }
        fun from(metadata:JSONObject):ParticipantDeletionOwner {
            val person=metadata.optJSONObject("participant") ?: error("记录缺少人员归属，不能删除")
            val id=scalar(person,"participant_id").ifBlank{scalar(person,"id")}
            check(id.isNotBlank()) { "记录缺少人员编号，不能删除" }
            val personKey=scalar(person,"person_key").ifBlank{scalar(person,"personKey")}
            val mode=scalar(metadata,"mode").ifBlank {
                if(metadata.has("experiment_session_id"))"experiment" else if(metadata.has("test_session_id"))"test" else ""
            }
            val group=scalar(metadata,if(mode=="test")"test_session_id" else "experiment_session_id")
            return ParticipantDeletionOwner(id,personKey,mode,group,metadata.optInt("segment_index",0),scalar(metadata,"calibration_role"))
        }
    }
}

internal interface ParticipantDeletionNode {
    val name:String
    val key:String
    val exists:Boolean
    val directory:Boolean
    val readable:Boolean
    val writable:Boolean
    val deletable:Boolean get()=writable
    val length:Long
    val modified:Long
    fun verify()
    fun children():List<ParticipantDeletionNode>
    fun open():InputStream
    fun delete():Boolean
}

internal interface ParticipantDeletionStorage {
    fun localRoots():List<ParticipantDeletionNode>
    fun persistedTreeUris():List<String>
    fun sharedRoot(uri:String):ParticipantDeletionNode
}

/** API26-28 counterpart to the public API29 isChildDocument check. Each edge
 * must be reproduced by a complete, strict provider child query, not inferred
 * from document-ID/URI string prefixes. The Android adapter owns this chain.
 */
internal object ParticipantDeletionAncestry {
    fun verify(rootId:String,currentId:String,chain:List<String>,children:(String)->List<String>) {
        check(rootId.isNotBlank() && currentId.isNotBlank() && chain.isNotEmpty() && chain.size<=32 &&
            chain.first()==rootId && chain.last()==currentId && chain.toSet().size==chain.size) {
            "共享文档枚举链无效，不能证明目录边界"
        }
        for(index in 1 until chain.size) {
            val ids=children(chain[index-1])
            check(ids.toSet().size==ids.size && ids.count{it==chain[index]}==1) {
                "共享文档不再属于已枚举的授权目录，不能删除"
            }
        }
    }
}

internal class ParticipantDeletionFileNode(private val file:File, private val boundary:File=file) : ParticipantDeletionNode {
    override val name get()=file.name
    override val key get()="file:"+file.canonicalPath
    override val exists get()=Files.exists(file.toPath(),LinkOption.NOFOLLOW_LINKS)
    override val directory get()=Files.isDirectory(file.toPath(),LinkOption.NOFOLLOW_LINKS)
    override val readable get()=file.canRead()
    override val writable get()=file.canWrite()
    override val length get()=if(directory)0L else file.length()
    override val modified get()=file.lastModified()
    override fun verify() {
        val root=boundary.canonicalFile.toPath()
        val absolute=file.absoluteFile.toPath().normalize()
        val declared=boundary.absoluteFile.toPath().normalize()
        check(absolute.startsWith(declared) && file.canonicalFile.toPath().startsWith(root)) { "记录路径越过保存目录" }
        if(exists) {
            // File.canonicalPath/isSymbolicLink alone do not detect Windows
            // junctions used by the JVM safety fixture. Follow the actual path
            // and reject any descendant alias, including an in-root link.
            val realRoot=declared.toRealPath()
            val expected=realRoot.resolve(declared.relativize(absolute)).normalize()
            check(absolute.toRealPath()==expected) { "记录路径含链接、junction或越过保存目录" }
        }
        var current=declared
        check(!Files.isSymbolicLink(current)) { "记录目录存在符号链接，不能删除" }
        for(part in declared.relativize(absolute)) {
            current=current.resolve(part)
            check(!Files.isSymbolicLink(current)) { "记录目录存在符号链接，不能删除" }
        }
        if(exists)check(directory || Files.isRegularFile(absolute,LinkOption.NOFOLLOW_LINKS)) { "记录路径不是普通文件或目录" }
    }
    override fun children():List<ParticipantDeletionNode> {
        verify();check(directory && readable) { "记录目录不可读取" }
        return (file.listFiles() ?: error("无法枚举记录目录")).map{ParticipantDeletionFileNode(it,boundary)}
    }
    override fun open():InputStream { verify();return file.inputStream() }
    override fun delete():Boolean { verify();return file.delete() }
}

private class ParticipantDeletionDocumentNode(private val context:Context,private val uri:Uri,
    private val boundary:Uri=uri,
    private val ancestry:List<String> = listOf(DocumentsContract.getDocumentId(boundary))) : ParticipantDeletionNode {
    private data class Info(val exists:Boolean,val name:String="",val mime:String="",val flags:Int=0,
                            val length:Long=0,val modified:Long=0)
    private var cached:Info?=null
    private fun info():Info=cached ?: queryInfo().also{cached=it}
    private fun grant(flags:Int)=context.checkCallingOrSelfUriPermission(uri,flags)==PackageManager.PERMISSION_GRANTED
    override val name get()=info().name.ifEmpty{DocumentsContract.getDocumentId(uri)}
    override val key get()="document:${uri.authority}:${DocumentsContract.getDocumentId(uri)}"
    override val exists get()=info().exists
    override val directory get()=info().mime==DocumentsContract.Document.MIME_TYPE_DIR
    override val readable get()=info().exists && grant(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    override val writable get()=info().exists && grant(Intent.FLAG_GRANT_WRITE_URI_PERMISSION) &&
        (info().flags and DocumentsContract.Document.FLAG_SUPPORTS_DELETE != 0 ||
         info().flags and DocumentsContract.Document.FLAG_SUPPORTS_WRITE != 0 ||
         directory && info().flags and DocumentsContract.Document.FLAG_DIR_SUPPORTS_CREATE != 0)
    override val deletable get()=info().exists && grant(Intent.FLAG_GRANT_WRITE_URI_PERMISSION) &&
        info().flags and DocumentsContract.Document.FLAG_SUPPORTS_DELETE != 0
    override val length get()=info().length
    override val modified get()=info().modified
    private fun queryInfo():Info {
        val columns=arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID,DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            DocumentsContract.Document.COLUMN_MIME_TYPE,DocumentsContract.Document.COLUMN_FLAGS,
            DocumentsContract.Document.COLUMN_SIZE,DocumentsContract.Document.COLUMN_LAST_MODIFIED)
        val cursor=context.contentResolver.query(uri,columns,null,null,null) ?: error("共享文档属性无法读取")
        cursor.use {
            check(!it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "共享文档仍在加载" }
            if(!it.moveToFirst()) {
                check(it.count==0 && !it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "共享文档查询未完成" }
                return Info(false)
            }
            fun string(column:String):String=it.getString(it.getColumnIndexOrThrow(column)) ?: error("共享文档缺少属性：$column")
            check(string(columns[0])==DocumentsContract.getDocumentId(uri)) { "共享文档属性编号不匹配" }
            val name=string(columns[1]);val mime=string(columns[2])
            check(name.isNotEmpty() && mime.isNotEmpty()) { "共享文档名称或类型不可读" }
            val flagColumn=it.getColumnIndexOrThrow(columns[3]);check(!it.isNull(flagColumn)) { "共享文档权限属性缺失" }
            val flags=it.getInt(flagColumn)
            fun number(column:String):Long {
                val index=it.getColumnIndexOrThrow(column)
                if(it.isNull(index)) {
                    check(mime==DocumentsContract.Document.MIME_TYPE_DIR) { "共享文件大小或修改时间不可读" }
                    return 0L
                }
                return it.getLong(index).also { value->check(value>=0) { "共享文档属性无效" } }
            }
            val size=if(mime==DocumentsContract.Document.MIME_TYPE_DIR)0L else number(columns[4])
            val modified=number(columns[5])
            check(!it.moveToNext() && !it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "共享文档属性不完整或重复" }
            return Info(true,name,mime,flags,size,modified)
        }
    }
    override fun verify() {
        cached=null
        check(uri.scheme=="content" && uri.authority==boundary.authority &&
            DocumentsContract.isTreeUri(uri) && DocumentsContract.isTreeUri(boundary) &&
            DocumentsContract.getTreeDocumentId(uri)==DocumentsContract.getTreeDocumentId(boundary)) { "共享记录URI越界" }
        val root=DocumentsContract.getDocumentId(boundary)
        val current=DocumentsContract.getDocumentId(uri)
        if(Build.VERSION.SDK_INT>=29) {
            check(current==root || DocumentsContract.isChildDocument(context.contentResolver,boundary,uri)) {
                "无法证明共享文档属于授权保存目录，不能删除"
            }
        } else {
            ParticipantDeletionAncestry.verify(root,current,ancestry) { parentId->
                queryChildIds(DocumentsContract.buildDocumentUriUsingTree(boundary,parentId))
            }
        }
        cached=queryInfo()
    }
    override fun children():List<ParticipantDeletionNode> {
        verify()
        // DocumentFile.listFiles catches query failures and can return an empty
        // or partial list. An empty result must never authorize a recursive
        // provider delete, so query the provider directly and fail closed.
        return queryChildIds(uri).map { id->
            val childUri=DocumentsContract.buildDocumentUriUsingTree(uri,id)
            ParticipantDeletionDocumentNode(context,childUri,boundary,ancestry+id).also{it.verify()}
        }
    }
    private fun queryChildIds(parent:Uri):List<String> {
        val childrenUri=DocumentsContract.buildChildDocumentsUriUsingTree(parent,
            DocumentsContract.getDocumentId(parent))
        val result=mutableListOf<String>()
        val cursor=context.contentResolver.query(childrenUri,
            arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID),null,null,null)
            ?: error("共享目录无法完整列出")
        cursor.use {
            check(!it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "共享目录仍在加载，不能删除" }
            val column=it.getColumnIndexOrThrow(DocumentsContract.Document.COLUMN_DOCUMENT_ID)
            while(it.moveToNext()) {
                val id=it.getString(column) ?: error("共享文档编号不可读")
                check(id.isNotBlank() && result.size<100_000) { "共享文档编号无效或目录过大" }
                result.add(id)
            }
            check(!it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "共享目录未加载完成" }
        }
        return result
    }
    override fun open():InputStream = context.contentResolver.openInputStream(uri) ?: error("共享记录无法读取")
    override fun delete():Boolean {
        val deleted=DocumentsContract.deleteDocument(context.contentResolver,uri);cached=null;return deleted
    }
}

private class AndroidParticipantDeletionStorage(private val context:Context) : ParticipantDeletionStorage {
    override fun localRoots():List<ParticipantDeletionNode> = (context.getExternalFilesDirs(null).filterNotNull()+context.filesDir)
        .map{ParticipantDeletionFileNode(File(it,"QAAS-Eyetracker"))}
    override fun persistedTreeUris():List<String> = context.contentResolver.persistedUriPermissions.map{it.uri}
        .filter{it.scheme=="content" && DocumentsContract.isTreeUri(it)}.map{it.toString()}
    override fun sharedRoot(uri:String):ParticipantDeletionNode {
        val parsed=Uri.parse(uri)
        require(parsed.scheme=="content" && DocumentsContract.isTreeUri(parsed)) { "共享保存位置不是已授权目录" }
        val root=DocumentsContract.buildDocumentUriUsingTree(parsed,DocumentsContract.getTreeDocumentId(parsed))
        return ParticipantDeletionDocumentNode(context,root)
    }
}
