package org.livechinese.r2t2_live_chinese

import android.app.Service
import android.content.Intent
import android.os.*
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.embedding.engine.dart.DartExecutor
import io.flutter.FlutterInjector
import io.flutter.plugin.common.MethodChannel

class CalibrationService : Service() {
    private var engine: FlutterEngine? = null
    private var busy = false
    private val messenger = Messenger(Handler(Looper.getMainLooper()) { msg ->
        if (msg.what != 1 || busy) return@Handler true
        busy = true
        val reply = msg.replyTo
        val request = msg.data.getString("request") ?: ""
        try {
            val ready = Message.obtain(null, 3)
            ready.data.putInt("pid", android.os.Process.myPid())
            reply.send(ready)
            val loader = FlutterInjector.instance().flutterLoader()
            loader.startInitialization(applicationContext)
            loader.ensureInitializationComplete(applicationContext, null)
            val e = FlutterEngine(applicationContext)
            engine = e
            val channel = MethodChannel(e.dartExecutor.binaryMessenger, "livechinese/calibration")
            channel.setMethodCallHandler { call, result ->
                when (call.method) {
                    "request" -> result.success(request)
                    "complete" -> {
                        result.success(null)
                        val response = Message.obtain(null, 2)
                        response.data.putString("result", call.arguments as? String ?: "")
                        try { reply.send(response) } catch (_: Exception) {}
                    }
                    else -> result.notImplemented()
                }
            }
            e.dartExecutor.executeDartEntrypoint(DartExecutor.DartEntrypoint(loader.findAppBundlePath(), "calibrationEntrypoint"))
        } catch (ex: Exception) {
            val response = Message.obtain(null, 2)
            response.data.putString("error", ex.toString())
            try { reply.send(response) } catch (_: Exception) {}
        }
        true
    })
    override fun onBind(intent: Intent): IBinder = messenger.binder
    override fun onDestroy() {
        // Do not wait for a blocked native call to return or destroy the engine
        // while it is executing. This process hosts calibration only.
        super.onDestroy()
        android.os.Process.killProcess(android.os.Process.myPid())
    }
}
