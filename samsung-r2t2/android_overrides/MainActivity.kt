package org.livechinese.r2t2_live_chinese

import android.Manifest
import android.app.Activity
import android.content.Context
import io.flutter.embedding.engine.FlutterEngineCache
import io.flutter.embedding.engine.dart.DartExecutor
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.IBinder
import android.os.Messenger
import android.os.Message
import android.content.ComponentName
import android.content.ServiceConnection
import android.os.PowerManager
import android.provider.Settings
import android.content.pm.PackageManager
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

class MainActivity : FlutterActivity() {
    override fun provideFlutterEngine(context: Context): FlutterEngine {
        val cache = FlutterEngineCache.getInstance()
        cache.get("livechinese-retained")?.let { return it }
        val engine = FlutterEngine(context.applicationContext)
        engine.dartExecutor.executeDartEntrypoint(DartExecutor.DartEntrypoint.createDefault())
        cache.put("livechinese-retained", engine)
        return engine
    }
    override fun shouldDestroyEngineWithHost(): Boolean = false
    private var transferResult: MethodChannel.Result? = null
    private var transferPath: String? = null
    private var exporting = false
    @Deprecated("Activity result API")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != 6051) return
        val reply = transferResult ?: return
        val path = transferPath ?: return
        val isExport = exporting
        transferResult = null
        transferPath = null
        val uri = data?.data
        if (resultCode != Activity.RESULT_OK || uri == null) { reply.success(false); return }
        val resolver = applicationContext.contentResolver
        Thread {
            try {
                val file = java.io.File(path)
                if (isExport) {
                    val output = resolver.openOutputStream(uri, "w") ?: error("Cannot open destination")
                    output.use { out -> file.inputStream().use { it.copyTo(out, 1024 * 1024) } }
                } else {
                    val input = resolver.openInputStream(uri) ?: error("Cannot open model")
                    input.use { source -> file.outputStream().use { out ->
                        val buffer = ByteArray(1024 * 1024)
                        var total = 0L
                        while (true) {
                            val n = source.read(buffer)
                            if (n < 0) break
                            total += n
                            require(total <= 1490915264L) { "Model file too large" }
                            out.write(buffer, 0, n)
                        }
                        require(total == 1490915264L) { "Incorrect model size" }
                    } }
                }
                runOnUiThread { reply.success(true) }
            } catch (e: Exception) {
                if (!isExport) java.io.File(path).delete()
                runOnUiThread { reply.error("TRANSFER", e.message, null) }
            }
        }.start()
    }
    private var trialBusy = false
    private fun runCalibration(request: String, result: MethodChannel.Result) {
        if (trialBusy) { result.error("BUSY", "Calibration trial running", null); return }
        trialBusy = true
        val handler = Handler(Looper.getMainLooper())
        var finished = false
        var bound = false
        var trialPid = 0
        lateinit var connection: ServiceConnection
        lateinit var timeout: Runnable
        fun finish(value: String?, error: String?) {
            if (finished) return
            finished = true
            handler.removeCallbacks(timeout)
            if (trialPid > 0 && trialPid != android.os.Process.myPid()) {
                try { android.os.Process.killProcess(trialPid) } catch (_: Exception) {}
            }
            if (bound) { try { unbindService(connection) } catch (_: Exception) {} }
            // Allow the previous bound service to exit before starting another.
            handler.postDelayed({
                trialBusy = false
                if (error != null) result.error("TRIAL", error, null) else result.success(value)
            }, 1000)
        }
        val reply = Messenger(Handler(Looper.getMainLooper()) { msg ->
            if (msg.what == 3) trialPid = msg.data.getInt("pid")
            if (msg.what == 2) finish(msg.data.getString("result"), msg.data.getString("error"))
            true
        })
        connection = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName, binder: IBinder) {
                try {
                    val msg = Message.obtain(null, 1)
                    msg.replyTo = reply
                    msg.data.putString("request", request)
                    Messenger(binder).send(msg)
                } catch (e: Exception) { finish(null, e.toString()) }
            }
            override fun onServiceDisconnected(name: ComponentName) {
                val detail = if (android.os.Build.VERSION.SDK_INT >= 30 && trialPid > 0) {
                    try {
                        val am = getSystemService(Context.ACTIVITY_SERVICE) as android.app.ActivityManager
                        am.getHistoricalProcessExitReasons(packageName, trialPid, 1).firstOrNull()?.let {
                            " reason=${it.reason} status=${it.status} description=${it.description}"
                        } ?: ""
                    } catch (_: Exception) { "" }
                } else ""
                finish(null, "Native trial process exited" + detail)
            }
            override fun onBindingDied(name: ComponentName) { finish(null, "Native trial binding died") }
            override fun onNullBinding(name: ComponentName) { finish(null, "Native trial unavailable") }
        }
        timeout = Runnable { finish(null, "Calibration trial timed out") }
        val probe = try { org.json.JSONObject(request).optString("probe") } catch (_: Exception) { "" }
        handler.postDelayed(timeout, if (probe == "hang") 10000L else 300000L)
        try {
            bound = bindService(Intent(this, CalibrationService::class.java), connection, Context.BIND_AUTO_CREATE)
            if (!bound) finish(null, "Cannot start calibration process")
        } catch (e: Exception) { finish(null, e.toString()) }
    }
    private var liveConnection: ServiceConnection? = null
    private var liveRemote: Messenger? = null
    private var livePid = 0
    private val liveHandler = Handler(Looper.getMainLooper())
    private var liveDeadline: Runnable? = null
    private var ciLiveEvent: ((String)->Unit)? = null
    private var ciLiveLost: ((String)->Unit)? = null
    private fun closeLive() {
        liveDeadline?.let { liveHandler.removeCallbacks(it) }
        liveDeadline = null
        val conn = liveConnection
        liveConnection = null
        liveRemote = null
        if (livePid > 0 && livePid != android.os.Process.myPid()) {
            try { android.os.Process.killProcess(livePid) } catch (_: Exception) {}
        }
        livePid = 0
        if (conn != null) try { unbindService(conn) } catch (_: Exception) {}
    }
    private fun liveWatchdog(channel: MethodChannel, milliseconds: Long) {
        liveDeadline?.let { liveHandler.removeCallbacks(it) }
        liveDeadline = Runnable {
            closeLive()
            channel.invokeMethod("recognitionLost", "Native recognition watchdog expired")
            ciLiveLost?.invoke("timeout")
        }
        liveHandler.postDelayed(liveDeadline!!, milliseconds)
    }
    private fun startLive(request: String, channel: MethodChannel, result: MethodChannel.Result) {
        closeLive()
        lateinit var conn: ServiceConnection
        fun lost(reason: String) {
            if (liveConnection !== conn) return
            closeLive()
            channel.invokeMethod("recognitionLost", reason)
            ciLiveLost?.invoke(reason)
        }
        val reply = Messenger(Handler(Looper.getMainLooper()) { msg ->
            if (liveConnection === conn) {
                if (msg.what == 3) livePid = msg.data.getInt("pid")
                if (msg.what == 5) {
                    val event = msg.data.getString("event") ?: "{}"
                    val kind = try { org.json.JSONObject(event).optString("type") } catch (_: Exception) { "" }
                    if (kind in listOf("ready","started","processed","stopped","error")) {
                        liveDeadline?.let { liveHandler.removeCallbacks(it) }
                        liveDeadline = null
                    }
                    if (kind == "workerExit") lost("Recognition worker exited")
                    else { channel.invokeMethod("recognitionEvent",event); ciLiveEvent?.invoke(event) }
                }
            }
            true
        })
        conn = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName, binder: IBinder) {
                if (liveConnection !== this) return
                try {
                    val remote = Messenger(binder)
                    liveRemote = remote
                    val msg = Message.obtain(null, 1)
                    msg.replyTo = reply
                    msg.data.putString("request",request)
                    remote.send(msg)
                } catch (e: Exception) { lost(e.toString()) }
            }
            override fun onServiceDisconnected(name: ComponentName) { lost("Native recognition process exited") }
            override fun onBindingDied(name: ComponentName) { lost("Recognition binding died") }
            override fun onNullBinding(name: ComponentName) { lost("Recognition service unavailable") }
        }
        liveConnection = conn
        try {
            if (!bindService(Intent(this,LiveRecognitionService::class.java),conn,Context.BIND_AUTO_CREATE)) {
                closeLive();result.error("LIVE","Cannot bind recognition process",null);return
            }
            liveWatchdog(channel,180000)
            result.success(null)
        } catch (e: Exception) { closeLive();result.error("LIVE",e.toString(),null) }
    }
    private fun sendLive(command: String, channel: MethodChannel, result: MethodChannel.Result) {
        try {
            val remote = liveRemote ?: error("Recognition process unavailable")
            val msg = Message.obtain(null,4)
            msg.data.putString("command",command)
            remote.send(msg)
            liveWatchdog(channel,if (command.contains("probeHang")) 10000L else 90000L)
            result.success(null)
        } catch (e: Exception) { closeLive();result.error("LIVE",e.toString(),null) }
    }
    private val channelName = "livechinese/overlay"
    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        val channel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, channelName)
        SubtitleOverlayService.onDismiss = { channel.invokeMethod("overlayDismissed", null) }
        if (intent.getBooleanExtra("lc_calibration_ci", false)) {
            // No recognition model needed: exercise the actual release service,
            // native SIGABRT, hard timeout, and a subsequent successful trial.
            val tag = "LC_CALIBRATION_CI"
            fun sequence(index: Int) {
                val probes = listOf("ok", "crash", "ok", "hang", "ok")
                if (index == probes.size) {
                    android.util.Log.i(tag, "PASS all isolated trials")
                    val testReply = object : MethodChannel.Result {
                        override fun success(value: Any?) {}
                        override fun error(code:String,message:String?,details:Any?) { android.util.Log.e(tag,"FAIL live: $message") }
                        override fun notImplemented() { android.util.Log.e(tag,"FAIL live not implemented") }
                    }
                    fun liveSequence(stage: Int) {
                        if(stage==3){
                            closeLive();ciLiveEvent=null;ciLiveLost=null
                            android.util.Log.i(tag,"PASS all live isolation trials")
                            return
                        }
                        ciLiveEvent={ event ->
                            val kind=org.json.JSONObject(event).optString("type")
                            if(kind=="ready"){
                                val command=if(stage==0)"probeCrash" else if(stage==1)"probeHang" else "probeEcho"
                                sendLive(org.json.JSONObject().put("op",command).put("bytes",256).toString(),channel,testReply)
                            } else if(kind=="processed"&&stage==2&&org.json.JSONObject(event).optInt("bytes")==256){
                                android.util.Log.i(tag,"PASS live audio IPC recovery")
                                liveSequence(3)
                            }
                        }
                        ciLiveLost={ reason ->
                            if((stage==0&&reason.contains("exited"))||(stage==1&&reason=="timeout")){
                                android.util.Log.i(tag,"PASS live failure $stage")
                                liveHandler.postDelayed({liveSequence(stage+1)},1500)
                            } else android.util.Log.e(tag,"FAIL live stage $stage: $reason")
                        }
                        startLive(org.json.JSONObject().put("probe","live").toString(),channel,testReply)
                    }
                    liveSequence(0)
                    return
                }
                val probe = probes[index]
                runCalibration(org.json.JSONObject().put("probe", probe).toString(), object : MethodChannel.Result {
                    override fun success(value: Any?) {
                        if (probe == "ok" && (value as? String)?.contains("\"probe\":\"ok\"") == true) {
                            android.util.Log.i(tag, "PASS step $index $probe")
                            sequence(index + 1)
                        } else android.util.Log.e(tag, "FAIL unexpected success $index $probe")
                    }
                    override fun error(code: String, message: String?, details: Any?) {
                        val expected = (probe == "crash" && message?.contains("exited") == true) ||
                            (probe == "hang" && message?.contains("timed out") == true)
                        if (expected) {
                            android.util.Log.i(tag, "PASS step $index $probe")
                            sequence(index + 1)
                        } else android.util.Log.e(tag, "FAIL step $index $probe: $message")
                    }
                    override fun notImplemented() { android.util.Log.e(tag, "FAIL not implemented") }
                })
            }
            Handler(Looper.getMainLooper()).postDelayed({ sequence(0) }, 2000)
        }
        channel.setMethodCallHandler { call, result ->
                when (call.method) {
                    "calibrationTrial" -> runCalibration(call.arguments as String, result)
                    "startRecognition" -> startLive(call.arguments as String, channel, result)
                    "recognitionCommand" -> sendLive(call.arguments as String, channel, result)
                    "closeRecognition" -> { closeLive(); result.success(null) }
                    "thermalStatus" -> {
                        val power = getSystemService(Context.POWER_SERVICE) as PowerManager
                        result.success(if (Build.VERSION.SDK_INT >= 29) power.currentThermalStatus else -1)
                    }
                    "importModel", "exportModel" -> {
                        if (transferResult != null) { result.error("BUSY", "Transfer already active", null) }
                        else {
                            val path = call.argument<String>("path")
                            if (path == null) result.error("PATH", "Missing model path", null)
                            else try {
                                exporting = call.method == "exportModel"
                                val picker = Intent(if (exporting) Intent.ACTION_CREATE_DOCUMENT else Intent.ACTION_OPEN_DOCUMENT)
                                picker.addCategory(Intent.CATEGORY_OPENABLE)
                                picker.type = if (exporting) "application/octet-stream" else "*/*"
                                if (exporting) picker.putExtra(Intent.EXTRA_TITLE, "confucius4-r2t2-q4_k.gguf")
                                transferResult = result
                                transferPath = path
                                startActivityForResult(picker, 6051)
                            } catch (e: Exception) {
                                transferResult = null; transferPath = null
                                result.error("PICKER", e.message, null)
                            }
                        }
                    }
                    "availableStorage" -> {
                        val path = call.argument<String>("path")
                        if (path == null) result.error("STORAGE", "Missing path", null)
                        else try { result.success(android.os.StatFs(path).availableBytes) }
                        catch (e: Exception) { result.error("STORAGE", e.message, null) }
                    }
                    "hasOverlayPermission" -> result.success(Settings.canDrawOverlays(this))
                    "requestOverlayPermission" -> {
                        val intent = Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                            Uri.parse("package:$packageName"))
                        startActivity(intent)
                        result.success(null)
                    }
                    "keepModelWarm", "startMicService", "stopMicService" -> {
                        try {
                            if (Build.VERSION.SDK_INT >= 24 && call.method != "keepModelWarm") {
                                val power = getSystemService(Context.POWER_SERVICE) as PowerManager
                                if (power.isSustainedPerformanceModeSupported) window.setSustainedPerformanceMode(call.method == "startMicService")
                            }
                            val intent = Intent(this, SubtitleOverlayService::class.java)
                            intent.action = when (call.method) {
                                "startMicService" -> SubtitleOverlayService.ACTION_MIC
                                "stopMicService" -> SubtitleOverlayService.ACTION_IDLE
                                else -> SubtitleOverlayService.ACTION_WARM
                            }
                            if (call.method == "stopMicService" && SubtitleOverlayService.instance != null) {
                                SubtitleOverlayService.instance?.setMicActive(false)
                            } else if (call.method != "stopMicService") {
                                androidx.core.content.ContextCompat.startForegroundService(this, intent)
                            }
                            result.success(null)
                        } catch (e: Exception) { result.error("SERVICE", e.message, null) }
                    }
                    "stopOverlay" -> { 
                        SubtitleOverlayService.instance?.hideOverlay()
                        result.success(null)
                    }
                    "startOverlay" -> {
                        if (!Settings.canDrawOverlays(this)) {
                            result.error("NO_OVERLAY", "Enable Display over other apps for Live Chinese.", null)
                        } else {
                            try {
                                val intent = Intent(this, SubtitleOverlayService::class.java)
                                intent.action = SubtitleOverlayService.ACTION_SHOW
                                androidx.core.content.ContextCompat.startForegroundService(this, intent)
                                result.success(null)
                            } catch (e: Exception) {
                                result.error("SERVICE", e.message, null)
                            }
                        }
                    }
                    "setCaptions" -> {
                        val lines = call.argument<List<String>>("lines") ?: emptyList()
                        SubtitleOverlayService.instance?.setLines(lines)
                        result.success(null)
                    }
                    else -> result.notImplemented()
                }
            }
    }
}
