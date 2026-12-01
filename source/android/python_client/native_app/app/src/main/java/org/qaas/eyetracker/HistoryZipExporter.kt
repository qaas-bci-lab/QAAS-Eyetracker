package org.qaas.eyetracker

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.DocumentsContract
import org.json.JSONObject
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.nio.file.Files
import java.nio.file.LinkOption
import java.security.MessageDigest
import java.time.Instant
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.UUID
import java.util.zip.Deflater
import java.util.zip.ZipEntry
import java.util.zip.ZipFile
import java.util.zip.ZipOutputStream

/** Blocking export. The caller must wait for capture/close and serialize this
 * operation with capture, deletion and other exports. Source files are read-only.
 */
class HistoryZipExporter internal constructor(private val storage: HistoryZipStorage) {
    constructor(context: Context) : this(AndroidHistoryZipStorage(context.applicationContext))

    data class Result(val uri: String, val name: String, val sessionCount: Int,
                      val mode: String = "", val expectedSessionCount: Int = 1)
    data class Group(val recordPath: String, val recordPaths: List<String>, val mode: String,
                     val participantId: String, val name: String) {
        val sessionCount: Int get() = recordPaths.size
    }
    /** Owned cache file only. The caller must close it even after cancellation. */
    class TemporaryArchive internal constructor(val file: File, val name: String, val sha256: String,
        val sessionCount: Int, val mode: String, val expectedSessionCount: Int,
        internal val verifySourceUnchanged: () -> Unit) : java.io.Closeable {
        override fun close() { check(!file.exists() || file.delete()) { "本次临时ZIP未能清理：${file.name}" } }
    }
    private data class Record(val root:File,val folder:File,val metadata:JSONObject,val metadataHash:String) {
        val container:File get()=folder.parentFile!!
        val personFolder:File get()=container.parentFile!!
    }
    private data class Item(val root:File,val file:File,val entry:String,val directory:Boolean,
                            val size:Long,val modified:Long,val metadataHash:String?)

    private data class Selection(val roots: List<File>, val selected: Record, val records: List<Record>)

    private fun selection(recordPath: String, checkpoint: () -> Unit = {}): Selection {
        checkpoint()
        val roots=storage.localRoots().filter{Files.exists(it.toPath(),LinkOption.NOFOLLOW_LINKS)}
            .distinctBy{it.canonicalPath}
        val folder=File(recordPath)
        require(folder.isAbsolute && folder.toPath().normalize()==folder.toPath()) { "历史记录路径无效" }
        val root=roots.singleOrNull { folder.toPath().startsWith(it.absoluteFile.toPath().normalize()) }
            ?: error("只能导出应用自有保存目录中的历史记录")
        val selected=readRecord(root,folder)
        val records=selectRecords(selected,roots,checkpoint)
        records.forEach(::requireSaved)
        return Selection(roots,selected,records)
    }

    /** Deduplicate chosen segment paths into the same groups used by ZIP export.
     * Tests/legacy experiments remain one path; no time/name-based pairing.
     */
    fun groups(recordPaths: List<String>, isCancelled: () -> Boolean = { false }): List<Group> {
        val result=linkedMapOf<List<String>,Group>()
        for(path in recordPaths) {
            val chosen=selection(path) { checkCancelled(isCancelled) }
            val paths=chosen.records.map{it.folder.canonicalPath}.sorted()
            result.putIfAbsent(paths,Group(chosen.selected.folder.canonicalPath,paths,
                text(chosen.selected.metadata,"mode"),identity(chosen.selected.metadata).first,chosen.selected.personFolder.name))
        }
        return result.values.toList()
    }

    /** Build a verified, streamed cache ZIP without requiring a SAF destination. */
    fun prepareTemporary(recordPath: String, onProgress: (Int,String) -> Unit = {_,_->},
                         isCancelled: () -> Boolean = { false }): TemporaryArchive {
        val checkpoint={checkCancelled(isCancelled)}
        onProgress(0,"正在核对实验分组")
        val chosen=selection(recordPath,checkpoint)
        val roots=chosen.roots;val selected=chosen.selected;val records=chosen.records
        val folder=selected.folder;val root=selected.root
        val initial=collect(records,checkpoint)
        val cache=storage.cacheDirectory()
        if(!cache.exists())check(cache.mkdirs()) { "无法创建应用临时导出目录" }
        check(cache.isDirectory && cache.canWrite() && !Files.isSymbolicLink(cache.toPath())) { "临时导出目录不可写或含链接" }
        check(roots.none{cache.canonicalFile.toPath().startsWith(it.canonicalFile.toPath())}) { "临时ZIP不能放在原始记录目录内" }
        val temporary=File.createTempFile("qaas-history-",".zip",cache)
        try {
            val hashes=linkedMapOf<String,String>()
            val total=initial.filter{!it.directory}.sumOf{it.size}.coerceAtLeast(1L)
            var copied=0L;var last=-1
            fun progress(value:Int,label:String) { if(value!=last){checkpoint();last=value;onProgress(value,label)} }
            progress(3,"正在压缩ZIP")
            ZipOutputStream(BufferedOutputStream(FileOutputStream(temporary))).use { archive->
                archive.setLevel(Deflater.BEST_SPEED)
                for(item in initial) {
                    checkpoint()
                    verify(item.root,item.file)
                    check(matches(item)) { "记录文件在导出期间发生变化，请保存完成后重试" }
                    val entry=ZipEntry(item.entry).apply{time=item.modified}
                    archive.putNextEntry(entry)
                    if(!item.directory) {
                        val digest=MessageDigest.getInstance("SHA-256")
                        var count=0L
                        item.file.inputStream().use{input->copy(input,archive,checkpoint){buffer,size->
                            digest.update(buffer,0,size);count+=size;copied+=size
                            progress(3+(copied.toDouble()/total*79).toInt().coerceAtMost(79),"正在压缩ZIP")}}
                        check(count==item.size && matches(item)) { "记录文件仍在写入，已停止导出" }
                        val hash=hex(digest.digest())
                        check(item.metadataHash==null || item.metadataHash==hash) { "记录信息在导出期间改变" }
                        hashes[item.entry]=hash
                    }
                    archive.closeEntry()
                }
            }
            progress(83,"正在校验ZIP")
            ZipFile(temporary).use { zip->
                val entries=zip.entries().asSequence().toList()
                check(entries.map{it.name}.toSet()==initial.map{it.entry}.toSet() && entries.size==initial.size) { "临时ZIP文件清单校验失败" }
                check(initial.all{item->item.directory || zip.getEntry(item.entry).size==item.size}) { "临时ZIP文件大小校验失败" }
            }
            val stamp=DateTimeFormatter.ofPattern("yyyyMMdd'T'HHmmss'Z'",Locale.ROOT).withZone(ZoneOffset.UTC).format(Instant.now())
            val person=selected.personFolder.name.replace(Regex("[^\\p{L}\\p{N}._-]"),"_").take(40).ifEmpty{"record"}
            val mode=text(selected.metadata,"mode")
            val groupId=if(mode=="experiment")group(selected.metadata) else ""
            val testIndex=text(selected.metadata,"test_index").toIntOrNull()?.takeIf{it>0}
            val run=if(mode=="test")testIndex?.let{"test$it"} ?: "test-record"
                else if(groupId.isBlank())"experiment-legacy" else "experiment-${hex(MessageDigest.getInstance("SHA-256").digest(groupId.toByteArray(Charsets.UTF_8))).take(12)}"
            val name="QAAS-Eyetracker-$person-$run-$stamp-${UUID.randomUUID()}.zip"
            val revalidate={
                checkpoint()
                val finalRecords=selectRecords(readRecord(root,folder),roots,checkpoint)
                check(finalRecords.map{it.folder.canonicalPath}.toSet()==records.map{it.folder.canonicalPath}.toSet()) {
                    "实验分段在写入ZIP期间发生变化，请重试"
                }
                finalRecords.forEach(::requireSaved)
                val finalItems=collect(finalRecords,checkpoint)
                check(finalItems==initial) { "记录目录在写入ZIP期间发生变化，已停止导出" }
                for(item in finalItems.filter{!it.directory}) {
                    check(sha(item.file,checkpoint)==hashes.getValue(item.entry) && matches(item)) { "原始文件内容在导出期间改变，已停止导出" }
                }
            }
            progress(85,"正在核对原始文件")
            revalidate()
            progress(95,"正在计算ZIP校验值")
            val expected=sha(temporary,checkpoint)
            val expectedSegments=if(mode=="experiment" && groupId.isNotBlank())segment(selected.metadata,"segment_count") else 1
            progress(100,"ZIP已准备完成")
            return TemporaryArchive(temporary,name,expected,records.size,mode,expectedSegments,revalidate)
        } catch(error:Exception) {
            if(!temporary.delete() && temporary.exists())error.addSuppressed(IllegalStateException("本次临时ZIP未能清理"))
            throw error
        }
    }

    fun export(recordPath: String, treeUri: String): Result {
        storage.validateDestination(treeUri)
        val temporary=prepareTemporary(recordPath)
        var destination:HistoryZipTarget?=null
        try {
            val target=storage.createTarget(treeUri,temporary.name)
            destination=target
            target.output().use{output->temporary.file.inputStream().use{input->copy(input,output)}}
            var readBytes=0L
            val digest=MessageDigest.getInstance("SHA-256")
            target.input().use{input->copy(input,null){buffer,size->digest.update(buffer,0,size);readBytes+=size}}
            check(readBytes==temporary.file.length() && hex(digest.digest())==temporary.sha256) { "共享ZIP写入后校验失败" }
            temporary.verifySourceUnchanged()
            return Result(target.uri,target.name,temporary.sessionCount,temporary.mode,temporary.expectedSessionCount)
        } catch(error:Exception) {
            val created=destination
            if(created!=null) {
                try { check(created.delete()) { "本次新建ZIP未能清理：${created.name}" } }
                catch(cleanup:Exception) {
                    error.addSuppressed(cleanup)
                    throw IllegalStateException("ZIP导出失败，原始记录未修改；本次新建文件可能残留，请检查：${created.name}",error)
                }
            }
            throw IllegalStateException("ZIP导出失败，原始记录未修改：${error.message}",error)
        } finally {
            temporary.close()
        }
    }

    private fun readRecord(root:File,folder:File):Record {
        verify(root,folder)
        val relative=root.absoluteFile.toPath().normalize().relativize(folder.absoluteFile.toPath().normalize())
        check(relative.nameCount==3 && folder.name=="record" && folder.isDirectory) { "历史记录必须位于人员／会话／record目录" }
        val metadata=File(folder,"session.json");verify(root,metadata)
        val bytes=readMetadata(metadata)
        val parsed=CaptureJson.parse(bytes.toString(Charsets.UTF_8).removePrefix("\uFEFF"))
        check(text(parsed,"mode") in listOf("experiment","test")) { "历史记录缺少有效的实验／测试类型" }
        identity(parsed)
        return Record(root,folder,parsed,hex(MessageDigest.getInstance("SHA-256").digest(bytes)))
    }

    private fun selectRecords(selected:Record,roots:List<File>,checkpoint:()->Unit={}):List<Record> {
        if(text(selected.metadata,"mode")=="test")return listOf(selected)
        val group=group(selected.metadata)
        if(group.isEmpty())return listOf(selected) // Legacy independent experiment: preserve it without inventing pairing.
        val chosen=linkedMapOf<String,Record>()
        var inspected=0
        for(root in roots) {
            verify(root,root)
            for(person in children(root,root).filter{it.isDirectory}) {
                for(container in children(root,person).filter{it.isDirectory}) {
                    checkpoint()
                    val folder=File(container,"record")
                    if(!Files.exists(folder.toPath(),LinkOption.NOFOLLOW_LINKS))continue
                    verify(root,folder)
                    if(!folder.isDirectory)continue
                    val metadata=File(folder,"session.json")
                    if(!Files.exists(metadata.toPath(),LinkOption.NOFOLLOW_LINKS)) {
                        check(children(root,folder).isEmpty()) { "发现缺少记录信息的历史目录，无法确认实验配对" }
                        continue
                    }
                    check(++inspected<=MAX_ENTRIES) { "历史记录过多，无法完整确认实验配对" }
                    val record=readRecord(root,folder)
                    if(text(record.metadata,"mode")=="experiment" && group(record.metadata)==group && sameIdentity(selected.metadata,record.metadata))
                        chosen[folder.canonicalPath]=record
                }
            }
        }
        check(selected.folder.canonicalPath in chosen) { "所选历史记录在扫描时改变" }
        val count=segment(selected.metadata,"segment_count")
        val indices=mutableSetOf<Int>()
        for(record in chosen.values) {
            check(segment(record.metadata,"segment_count")==count) { "实验分段数量信息不一致" }
            val index=segment(record.metadata,"segment_index")
            check(index<=count && indices.add(index)) { "同一实验组存在重复或无效分段，不能合并导出" }
        }
        return chosen.values.sortedBy{segment(it.metadata,"segment_index")}
    }

    private fun requireSaved(record:Record) {
        val state=text(record.metadata,"acquisition_state")
        check(state !in listOf("recording","recording_failed") && text(record.metadata,"stop_reason").isNotBlank()) {
            "记录尚未完成保存或录制失败，请关闭采集后再导出"
        }
    }

    private fun collect(records:List<Record>,checkpoint:()->Unit={}):List<Item> {
        val items=linkedMapOf<String,Item>()
        val folded=mutableSetOf<String>()
        fun add(root:File,file:File,walk:Boolean,depth:Int) {
            checkpoint()
            check(depth<=24 && items.size<MAX_ENTRIES) { "记录目录过深或文件过多" }
            verify(root,file)
            val partial=file.name.lowercase(Locale.ROOT)
            check(!partial.endsWith(".partial") && !partial.contains(".partial.") && partial!=".processing_pending") {
                "记录含未完成的临时文件，请保存完成后导出：${file.name}"
            }
            val directory=file.isDirectory
            val relative=root.absoluteFile.toPath().normalize().relativize(file.absoluteFile.toPath().normalize()).joinToString("/")
            check(relative.isNotEmpty() && !relative.startsWith("/") && '\\' !in relative && '\u0000' !in relative &&
                relative.split('/').none{it in listOf(".","..","")}) { "ZIP路径不安全" }
            val entry=relative+if(directory)"/" else ""
            val metadataHash=if(!directory && file.name in listOf("session.json","manifest.json"))sha(file) else null
            val item=Item(root,file,entry,directory,if(directory)0 else file.length(),file.lastModified(),metadataHash)
            val previous=items[entry]
            if(previous!=null) {
                check(previous.file.canonicalPath==file.canonicalPath && previous==item) { "ZIP目录存在同名记录，不能覆盖合并" }
                return
            }
            check(folded.add(entry.lowercase(Locale.ROOT))) { "ZIP目录存在大小写冲突，电脑解压可能覆盖文件" }
            items[entry]=item
            if(walk && directory)children(root,file).sortedBy{it.name}.forEach{add(root,it,true,depth+1)}
        }
        for(record in records) {
            verify(record.root,File(record.folder,"session.json"))
            check(sha(File(record.folder,"session.json"))==record.metadataHash) { "实验记录信息已改变" }
            add(record.root,record.personFolder,false,0)
            add(record.root,record.container,true,1)
        }
        return items.values.sortedBy{it.entry}
    }

    companion object {
        private const val MAX_ENTRIES=100_000
        private fun text(value:JSONObject,key:String)=CaptureJson.value(value,key)?.toString() ?: ""
        private fun identity(metadata:JSONObject):Pair<String,String> {
            val person=metadata.optJSONObject("participant") ?: error("历史记录缺少人员信息")
            check(text(person,"participant_id").isBlank() || text(person,"id").isBlank() || text(person,"participant_id")==text(person,"id")) { "历史记录人员编号信息冲突" }
            check(text(person,"person_key").isBlank() || text(person,"personKey").isBlank() || text(person,"person_key")==text(person,"personKey")) { "历史记录人员身份信息冲突" }
            val id=text(person,"participant_id").ifBlank{text(person,"id")}
            check(id.isNotBlank()) { "历史记录缺少人员编号" }
            return id to text(person,"person_key").ifBlank{text(person,"personKey")}
        }
        private fun sameIdentity(left:JSONObject,right:JSONObject):Boolean {
            val a=identity(left);val b=identity(right)
            return if(a.second.isNotBlank() || b.second.isNotBlank()) a.second.isNotBlank() && a.second==b.second else a.first==b.first
        }
        private fun group(metadata:JSONObject):String {
            val primary=text(metadata,"experiment_session_id").ifBlank{""}
            val legacy=text(metadata,"session_group_id").ifBlank{""}
            check(primary.isEmpty() || legacy.isEmpty() || primary==legacy) { "实验组编号信息冲突，不能合并导出" }
            return primary.ifEmpty{legacy}
        }
        private fun segment(metadata:JSONObject,key:String):Int {
            val value=CaptureJson.value(metadata,key)
            check((value is Int || value is Long) && value.toString().toIntOrNull() in 1..2) { "实验分段编号或数量无效" }
            return value.toString().toInt()
        }
        private fun verify(root:File,file:File) {
            val declared=root.absoluteFile.toPath().normalize();val path=file.absoluteFile.toPath().normalize()
            check(path.startsWith(declared) && Files.exists(path,LinkOption.NOFOLLOW_LINKS)) { "记录路径不存在或越过应用保存目录" }
            val realRoot=declared.toRealPath()
            check(path.toRealPath()==realRoot.resolve(declared.relativize(path)).normalize()) { "记录路径含符号链接或junction，不能导出" }
            var current=declared
            check(!Files.isSymbolicLink(current)) { "记录目录含符号链接" }
            for(part in declared.relativize(path)){current=current.resolve(part);check(!Files.isSymbolicLink(current)) { "记录目录含符号链接" }}
            check((Files.isDirectory(path,LinkOption.NOFOLLOW_LINKS) || Files.isRegularFile(path,LinkOption.NOFOLLOW_LINKS)) && file.canRead()) { "记录文件类型无效或不可读" }
        }
        private fun children(root:File,directory:File):List<File> {
            verify(root,directory)
            check(directory.isDirectory) { "记录目录无效" }
            return (directory.listFiles() ?: error("记录目录无法完整列出")).toList().also{values->values.forEach{verify(root,it)}}
        }
        private fun matches(item:Item)=item.file.isDirectory==item.directory &&
            (item.directory || item.file.length()==item.size) && item.file.lastModified()==item.modified
        private fun readMetadata(file:File):ByteArray {
            check(file.isFile && file.length()<=64L*1024*1024) { "记录信息过大或不是文件" }
            val output=ByteArrayOutputStream()
            file.inputStream().use{input->copy(input,output){_,size->check(output.size().toLong()+size<=64L*1024*1024) { "记录信息过大" }}}
            return output.toByteArray()
        }
        private fun hex(bytes:ByteArray)=bytes.joinToString(""){"%02x".format(it.toInt() and 255)}
        private fun checkCancelled(isCancelled:()->Boolean) {
            if(isCancelled() || Thread.currentThread().isInterrupted)throw java.util.concurrent.CancellationException("传输已取消")
        }
        private fun sha(file:File,checkpoint:()->Unit={}):String {
            val digest=MessageDigest.getInstance("SHA-256")
            file.inputStream().use{input->copy(input,null,checkpoint){buffer,size->digest.update(buffer,0,size)}}
            return hex(digest.digest())
        }
        private fun copy(input:InputStream,output:OutputStream?,checkpoint:()->Unit={},consume:(ByteArray,Int)->Unit={_,_->}) {
            val buffer=ByteArray(64*1024)
            while(true){checkpoint();val size=input.read(buffer);if(size<0)break;consume(buffer,size);output?.write(buffer,0,size)}
        }
    }
}

internal interface HistoryZipStorage {
    fun localRoots():List<File>
    fun cacheDirectory():File
    fun validateDestination(treeUri:String)
    fun createTarget(treeUri:String,name:String):HistoryZipTarget
}
internal interface HistoryZipTarget {
    val uri:String
    val name:String
    fun output():OutputStream
    fun input():InputStream
    fun delete():Boolean
}

/** Creates only a newly proved child ID. No existing target is opened/truncated. */
private class AndroidHistoryZipStorage(private val context:Context):HistoryZipStorage {
    override fun localRoots()=(context.getExternalFilesDirs(null).filterNotNull()+context.filesDir).map{File(it,"QAAS-Eyetracker")}
    override fun cacheDirectory()=File(context.cacheDir,"history_zip")
    private fun root(treeUri:String):Uri {
        val tree=Uri.parse(treeUri)
        require(tree.scheme=="content" && DocumentsContract.isTreeUri(tree)) { "请通过系统文件管理器选择ZIP导出文件夹" }
        val root=DocumentsContract.buildDocumentUriUsingTree(tree,DocumentsContract.getTreeDocumentId(tree))
        check(context.checkCallingOrSelfUriPermission(root,Intent.FLAG_GRANT_READ_URI_PERMISSION)==PackageManager.PERMISSION_GRANTED &&
            context.checkCallingOrSelfUriPermission(root,Intent.FLAG_GRANT_WRITE_URI_PERMISSION)==PackageManager.PERMISSION_GRANTED) { "导出文件夹授权已失效，请重新选择" }
        return root
    }
    override fun validateDestination(treeUri:String) {
        val root=root(treeUri)
        val columns=arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID,DocumentsContract.Document.COLUMN_MIME_TYPE,DocumentsContract.Document.COLUMN_FLAGS)
        val cursor=context.contentResolver.query(root,columns,null,null,null) ?: error("导出目录无法读取")
        cursor.use {
            check(!it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false) && it.moveToFirst()) { "导出目录不存在或仍在加载" }
            check(it.getString(it.getColumnIndexOrThrow(columns[0]))==DocumentsContract.getDocumentId(root) &&
                it.getString(it.getColumnIndexOrThrow(columns[1]))==DocumentsContract.Document.MIME_TYPE_DIR) { "导出位置不是目录" }
            val flags=it.getColumnIndexOrThrow(columns[2]);check(!it.isNull(flags) && it.getInt(flags) and DocumentsContract.Document.FLAG_DIR_SUPPORTS_CREATE != 0) { "导出目录不允许创建文件" }
            check(!it.moveToNext() && !it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "导出目录查询不完整" }
        }
    }
    private fun children(root:Uri):Map<String,String> {
        val columns=arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID,DocumentsContract.Document.COLUMN_DISPLAY_NAME)
        val children=DocumentsContract.buildChildDocumentsUriUsingTree(root,DocumentsContract.getDocumentId(root))
        val cursor=context.contentResolver.query(children,columns,null,null,null) ?: error("导出目录无法完整列出")
        val result=linkedMapOf<String,String>()
        cursor.use {
            check(!it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "导出目录仍在加载" }
            val idColumn=it.getColumnIndexOrThrow(columns[0]);val nameColumn=it.getColumnIndexOrThrow(columns[1])
            while(it.moveToNext()) {
                val id=it.getString(idColumn) ?: error("导出目录文档编号缺失")
                val name=it.getString(nameColumn) ?: error("导出目录文件名缺失")
                check(id.isNotBlank() && result.size<100_000 && result.put(id,name)==null) { "导出目录文档重复或过多" }
            }
            check(!it.extras.getBoolean(DocumentsContract.EXTRA_LOADING,false)) { "导出目录列出未完成" }
        }
        return result
    }
    override fun createTarget(treeUri:String,name:String):HistoryZipTarget {
        validateDestination(treeUri)
        val root=root(treeUri);val before=children(root)
        check(before.values.none{it.equals(name,true)}) { "导出文件名已存在，未覆盖任何文件" }
        val created=DocumentsContract.createDocument(context.contentResolver,root,"application/zip",name) ?: error("无法创建新的ZIP文件")
        check(created.scheme=="content" && created.authority==root.authority) { "导出提供器返回了无效文档，未写入" }
        val id=DocumentsContract.getDocumentId(created)
        check(id!=DocumentsContract.getDocumentId(root) && id !in before) { "导出提供器返回了既有文档，未写入或删除" }
        // Only a complete child enumeration proves this is the newly-created
        // target. If proof itself fails, leave the unproved URI untouched.
        val after=children(root)
        check(after[id]!=null) { "无法证明新ZIP位于导出目录，未写入" }
        val canonical=DocumentsContract.buildDocumentUriUsingTree(root,id)
        val actualName=after.getValue(id)
        val target=object:HistoryZipTarget {
            override val uri=canonical.toString()
            override val name=actualName
            override fun output()=context.contentResolver.openOutputStream(canonical,"wt") ?: error("新ZIP无法写入")
            override fun input()=context.contentResolver.openInputStream(canonical) ?: error("新ZIP无法读回校验")
            override fun delete()=DocumentsContract.deleteDocument(context.contentResolver,canonical)
        }
        if(actualName!=name || before.values.any{it.equals(actualName,true)}) {
            val removed=target.delete()
            error(if(removed)"导出提供器改变了文件名，已清理本次新建文件" else "导出文件名异常，本次新文件未能清理：$actualName")
        }
        return target
    }
}
