package org.qaas.eyetracker

import android.content.Context
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.SocketTimeoutException
import java.net.URI
import java.net.URLEncoder
import java.util.concurrent.Callable
import java.util.concurrent.CancellationException
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** LAN/adb-reverse transport only. The caller serializes upload with capture,
 * deletion and SAF export. All callbacks are delivered on Android's main thread.
 * A stopped discovery does not interrupt an upload; close cancels both.
 */
class CaptureTransferClient(context: Context) : java.io.Closeable {
    data class Target(val id: String, val name: String, val host: String, val port: Int,
                      val token: String, val instanceId: String, val usb: Boolean)
    data class Snapshot(val targets: List<Target> = emptyList(), val selectedTargetId: String? = null,
                        val scanning: Boolean = false, val message: String = "")
    data class Progress(val phase: String, val groupIndex: Int, val groupCount: Int,
                        val bytesSent: Long = 0, val bytesTotal: Long = 0,
                        val percent: Int = 0, val message: String = "")
    data class UploadResult(val archive: String, val importRoot: String, val sessionCount: Int, val filename: String)
    data class BatchResult(val uploaded: List<UploadResult>, val totalCount: Int) {
        val successCount: Int get() = uploaded.size
    }
    class BatchFailure(val completedCount: Int, val totalCount: Int, val cancelled: Boolean,
                       cause: Throwable) : IOException(
        "${if(cancelled) "传输已取消" else "传输未全部完成"}，已确认 $completedCount / $totalCount 组。" +
            "原始资料已保留；已成功接收的组仍在电脑中，未获确认的本组也可能已收到，可重新发送。${cause.message.orEmpty()}", cause)

    class UploadHandle internal constructor() {
        private val cancelled = AtomicBoolean(false)
        internal val connection = AtomicReference<HttpURLConnection?>(null)
        val isCancelled: Boolean get() = cancelled.get()
        fun cancel() { cancelled.set(true); connection.get()?.disconnect() }
        internal fun checkpoint() {
            if(isCancelled || Thread.currentThread().isInterrupted) throw CancellationException("用户取消")
        }
    }

    private val exporter = HistoryZipExporter(context.applicationContext)
    private val main = Handler(Looper.getMainLooper())
    private val discovery = Executors.newSingleThreadScheduledExecutor()
    private val healthWorkers = Executors.newFixedThreadPool(4)
    private val uploads = Executors.newSingleThreadExecutor()
    private val active = AtomicReference<UploadHandle?>(null)
    private val scanning = AtomicBoolean(false)
    @Volatile private var closed = false
    @Volatile private var started = false
    @Volatile private var listener: ((Snapshot) -> Unit)? = null
    @Volatile private var preferred: String? = null
    @Volatile private var snapshot = Snapshot()
    private var timer: ScheduledFuture<*>? = null
    val currentSnapshot: Snapshot get() = snapshot
    val isUploading: Boolean get() = active.get() != null

    @Synchronized fun start(onSnapshot: (Snapshot) -> Unit) {
        check(!closed) { "传输连接已关闭" }
        listener = onSnapshot
        postSnapshot(snapshot)
        if(started) return
        started = true
        timer = discovery.scheduleAtFixedRate({ scan() }, 0, 5, TimeUnit.SECONDS)
    }

    @Synchronized fun stop() {
        started = false
        timer?.cancel(false); timer = null
        snapshot = snapshot.copy(scanning = false)
        postSnapshot(snapshot)
    }

    fun selectTarget(id: String): Boolean {
        if(snapshot.targets.none { it.id == id }) return false
        preferred = id
        snapshot = snapshot.copy(selectedTargetId = selectedId(snapshot.targets))
        postSnapshot(snapshot)
        return true
    }

    fun upload(recordPaths: List<String>, target: Target, onProgress: (Progress) -> Unit,
               onComplete: (Result<BatchResult>) -> Unit): UploadHandle {
        check(!closed) { "传输连接已关闭" }
        require(recordPaths.isNotEmpty()) { "请选择要传输的历史记录" }
        validateHost(target.host)
        require(target.port == HTTP_PORT) { "电脑传输端口无效" }
        val handle = UploadHandle()
        check(active.compareAndSet(null, handle)) { "已有传输进行中" }
        val selected = recordPaths.toList()
        try {
            uploads.execute {
                val completed = mutableListOf<UploadResult>()
                var total = selected.size
                val result = runCatching {
                    handle.checkpoint()
                    progress(onProgress, Progress("compress", 0, total, message="正在核对所选实验分组"))
                    val groups = exporter.groups(selected) { handle.isCancelled }
                    total = groups.size
                    check(total > 0) { "没有可传输的记录" }
                    val current = health(target.host, target.usb, handle)
                    check(current.instanceId == target.instanceId) { "电脑接收端已重启，请重新选择电脑后传输" }
                    for((index, group) in groups.withIndex()) {
                        handle.checkpoint()
                        val archive = exporter.prepareTemporary(group.recordPath, { value, message ->
                            progress(onProgress, Progress("compress", index+1, total,
                                percent=batchPercent(index,total,value*.45), message=message))
                        }, { handle.isCancelled })
                        archive.use {
                            handle.checkpoint()
                            val uploaded = send(current, archive, handle) { sent, bytes, waiting ->
                                progress(onProgress, Progress(if(waiting) "waiting" else "upload", index+1,total,sent,bytes,
                                    batchPercent(index,total,if(waiting) 99.0 else 45.0+50.0*sent/bytes.coerceAtLeast(1)),
                                    if(waiting) "电脑正在校验并导入ZIP" else "正在发送ZIP"))
                            }
                            completed.add(uploaded)
                        }
                        progress(onProgress, Progress("complete",index+1,total,
                            percent=((index+1)*100/total),message="第 ${index+1} / $total 组已由电脑接收"))
                    }
                    BatchResult(completed.toList(), total)
                }.recoverCatching { error ->
                    throw BatchFailure(completed.size,total,handle.isCancelled || error is CancellationException,error)
                }
                active.compareAndSet(handle,null)
                main.post { if(!closed) onComplete(result) }
            }
        } catch(error: Exception) {
            active.compareAndSet(handle,null)
            throw error
        }
        return handle
    }

    private fun scan() {
        if(!started || closed || !scanning.compareAndSet(false,true)) return
        try {
            snapshot = snapshot.copy(scanning=true)
            postSnapshot(snapshot)
            val hosts = linkedSetOf("127.0.0.1")
            hosts.addAll(discover())
            // A missed broadcast need not lose a still-healthy previous PC.
            hosts.addAll(snapshot.targets.filter { !it.usb }.map { it.host })
            val probes = hosts.take(17).map { host -> Callable { runCatching { health(host,host=="127.0.0.1") }.getOrNull() } }
            val found = healthWorkers.invokeAll(probes, 2500, TimeUnit.MILLISECONDS).mapNotNull {
                if(it.isCancelled) null else runCatching { it.get() }.getOrNull()
            }.distinctBy { it.id }.sortedWith(compareByDescending<Target> { it.usb }.thenBy { it.name }.thenBy { it.host })
            if(!started || closed) return
            val selected = selectedId(found)
            snapshot = Snapshot(found,selected,false,if(found.isEmpty()) "未发现电脑，请打开处理端的接收窗口" else "")
            postSnapshot(snapshot)
        } catch(error: Exception) {
            if(started && !closed) {
                snapshot = snapshot.copy(scanning=false,message="连接检测未完成：${error.message.orEmpty()}")
                postSnapshot(snapshot)
            }
        } finally { scanning.set(false) }
    }

    private fun selectedId(found: List<Target>): String? {
        val usb = found.firstOrNull { it.usb }
        val manual = found.firstOrNull { it.id == preferred }
            ?: snapshot.targets.firstOrNull { it.id == preferred }?.let { previous ->
                found.firstOrNull { it.instanceId == previous.instanceId }
            }
        // Prefer USB for the same PC, including when USB appears after LAN.
        // A deliberate selection of a different PC remains authoritative.
        return if(manual != null && (usb == null || manual.instanceId != usb.instanceId)) manual.id
            else usb?.id ?: manual?.id ?: found.firstOrNull { it.id == snapshot.selectedTargetId }?.id ?: found.firstOrNull()?.id
    }

    private fun discover(): List<String> {
        val found = linkedSetOf<String>()
        val request = JSONObject().put("service","qaas-capture").put("version",1).toString().toByteArray(Charsets.UTF_8)
        DatagramSocket().use { socket ->
            socket.broadcast = true
            val broadcasts = linkedSetOf(InetAddress.getByName("255.255.255.255"))
            runCatching { NetworkInterface.getNetworkInterfaces()?.toList().orEmpty().filter { it.isUp && !it.isLoopback }
                .flatMap { it.interfaceAddresses }.mapNotNull { it.broadcast }.forEach { broadcasts.add(it) } }
            broadcasts.forEach { address -> runCatching { socket.send(DatagramPacket(request,request.size,address,DISCOVERY_PORT)) } }
            val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(650)
            while(started && !closed && System.nanoTime()<deadline && found.size<16) {
                socket.soTimeout = 150
                val packet = DatagramPacket(ByteArray(8192),8192)
                try { socket.receive(packet) } catch(_: SocketTimeoutException) { continue }
                if(!allowed(packet.address) || packet.address.isLoopbackAddress) continue
                runCatching {
                    val data = JSONObject(String(packet.data,packet.offset,packet.length,Charsets.UTF_8))
                    parseTarget(data,packet.address.hostAddress ?: error("电脑地址无效"),false)
                    found.add(packet.address.hostAddress!!)
                }
            }
        }
        return found.toList()
    }

    private fun health(host: String, usb: Boolean, handle: UploadHandle? = null): Target {
        validateHost(host)
        val connection = connect(host,HTTP_PORT,"/api/health")
        connection.connectTimeout = 800; connection.readTimeout = 1000
        if(handle != null) { handle.checkpoint(); handle.connection.set(connection) }
        try {
            connection.requestMethod = "GET"
            val status = connection.responseCode
            val json = response(connection,status)
            check(status == 200) { "电脑连接检测失败（HTTP $status）：${json.optString("error")}" }
            handle?.checkpoint()
            return parseTarget(json,host,usb)
        } finally {
            if(handle != null) handle.connection.compareAndSet(connection,null)
            connection.disconnect()
        }
    }

    private fun send(target: Target, archive: HistoryZipExporter.TemporaryArchive, handle: UploadHandle,
                     onBytes: (Long,Long,Boolean) -> Unit): UploadResult {
        handle.checkpoint()
        val connection = connect(target.host,target.port,"/api/upload")
        connection.connectTimeout = 3000; connection.readTimeout = 120_000
        handle.connection.set(connection)
        try {
            handle.checkpoint()
            connection.requestMethod = "POST"; connection.doOutput = true
            connection.setRequestProperty("Content-Type","application/zip")
            connection.setRequestProperty("Authorization","Bearer ${target.token}")
            connection.setRequestProperty("X-QAAS-Filename",URLEncoder.encode(archive.name,"UTF-8"))
            connection.setRequestProperty("X-QAAS-SHA256",archive.sha256)
            val total = archive.file.length()
            connection.setFixedLengthStreamingMode(total)
            connection.outputStream.use { output -> archive.file.inputStream().use { input ->
                val buffer = ByteArray(128*1024); var sent = 0L; var last = -1
                while(true) {
                    handle.checkpoint()
                    val count = input.read(buffer); if(count<0) break
                    output.write(buffer,0,count); sent += count
                    val percent = (sent.toDouble()*100/total.coerceAtLeast(1)).toInt()
                    if(percent!=last) { last=percent;onBytes(sent,total,false) }
                }
                check(sent==total) { "临时ZIP在发送时发生变化" }
            } }
            handle.checkpoint();onBytes(total,total,true)
            val status = connection.responseCode
            val json = response(connection,status)
            if(status !in 200..299 || !json.optBoolean("ok"))
                throw IOException("电脑接收失败（HTTP $status）：${json.optString("error",json.optString("message","请检查处理端"))}")
            val archivePath=json.optString("archive");val imported=json.optString("import_root");val count=json.optInt("session_count",0)
            check(archivePath.isNotBlank() && imported.isNotBlank() && count==archive.sessionCount) { "电脑返回的接收分段数量与ZIP不一致" }
            // A valid receipt is authoritative even when cancellation raced its
            // arrival: tell the caller that this group is already on the PC.
            return UploadResult(archivePath,imported,count,archive.name)
        } finally {
            handle.connection.compareAndSet(connection,null)
            connection.disconnect()
        }
    }

    private fun connect(host: String, port: Int, path: String): HttpURLConnection {
        validateHost(host)
        return (URI("http",null,host,port,path,null,null).toURL().openConnection() as HttpURLConnection).apply {
            instanceFollowRedirects=false;useCaches=false;setRequestProperty("Accept","application/json")
        }
    }

    private fun response(connection: HttpURLConnection, status: Int): JSONObject {
        val input = if(status in 200..299) connection.inputStream else connection.errorStream
        if(input==null) throw IOException("电脑未返回接收结果（HTTP $status）")
        val bytes = input.use { stream ->
            val out=ByteArrayOutputStream();val buffer=ByteArray(4096)
            while(true) { val n=stream.read(buffer);if(n<0) break
                check(out.size()+n<=64*1024) { "电脑响应过大" };out.write(buffer,0,n) }
            out.toByteArray()
        }
        return try { JSONObject(bytes.toString(Charsets.UTF_8)) }
        catch(error: Exception) { throw IOException("电脑返回了无效响应（HTTP $status）",error) }
    }

    private fun parseTarget(json: JSONObject, host: String, usb: Boolean): Target {
        validateHost(host)
        require(json.optString("service")=="qaas-processor" && json.optInt("version")==1 && json.optInt("port")==HTTP_PORT) { "不是兼容的QAAS接收端" }
        val instance=json.getString("instance_id");val token=json.getString("token")
        require(instance.isNotBlank() && instance.length<=200 && token.matches(Regex("[A-Za-z0-9_-]{16,256}"))) { "电脑接收端身份无效" }
        val name=json.optString("name").take(200).ifBlank { "QAAS处理端" }
        return Target("${if(usb) "usb" else "lan"}:$host:$instance",name,host,HTTP_PORT,token,instance,usb)
    }

    private fun postSnapshot(value: Snapshot) { main.post { if(!closed) listener?.invoke(value) } }
    private fun progress(callback: (Progress) -> Unit, value: Progress) { main.post { if(!closed) callback(value) } }
    override fun close() {
        if(closed) return
        closed=true;started=false;listener=null
        timer?.cancel(true);active.get()?.cancel()
        discovery.shutdownNow();healthWorkers.shutdownNow();uploads.shutdown()
    }

    companion object {
        const val DISCOVERY_PORT = 45871
        const val HTTP_PORT = 45872
        private fun batchPercent(index: Int, count: Int, fraction: Double) =
            ((index + fraction.coerceIn(0.0,100.0)/100)*100/count.coerceAtLeast(1)).toInt().coerceIn(0,100)
        private fun validateHost(host: String) {
            require(host.isNotBlank() && host.length<=128 &&
                (host.matches(Regex("[0-9.]+")) || (host.contains(':') && host.matches(Regex("[0-9a-fA-F:%._-]+"))))) { "电脑地址必须是本地网络IP" }
            require(allowed(InetAddress.getByName(host))) { "只能连接USB或局域网电脑" }
        }
        private fun allowed(address: InetAddress): Boolean {
            if(address.isAnyLocalAddress || address.isMulticastAddress) return false
            if(address.isLoopbackAddress || address.isLinkLocalAddress) return true
            val bytes=address.address
            if(address is Inet4Address) {
                val a=bytes[0].toInt() and 255;val b=bytes[1].toInt() and 255
                return a==10 || (a==172 && b in 16..31) || (a==192 && b==168)
            }
            return address is Inet6Address && (bytes[0].toInt() and 0xfe)==0xfc
        }
    }
}
