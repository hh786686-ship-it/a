package org.livechinese.r2t2_live_chinese

import android.app.Service
import android.content.Intent
import android.os.*
import io.flutter.FlutterInjector
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.embedding.engine.dart.DartExecutor
import io.flutter.plugin.common.MethodChannel

// Native recognition is never loaded in the UI process.
class LiveRecognitionService : Service() {
    private var engine: FlutterEngine? = null
    private var channel: MethodChannel? = null
    private val messenger = Messenger(Handler(Looper.getMainLooper()) { msg ->
        if (msg.what == 1 && engine == null) {
            val reply = msg.replyTo
            val initial = msg.data.getString("request") ?: ""
            fun emit(value: String) {
                val response = Message.obtain(null, 5)
                response.data.putString("event", value)
                try { reply.send(response) } catch (_: Exception) {}
            }
            try {
                val ready = Message.obtain(null, 3)
                ready.data.putInt("pid", android.os.Process.myPid())
                reply.send(ready)
                val loader = FlutterInjector.instance().flutterLoader()
                loader.startInitialization(applicationContext)
                loader.ensureInitializationComplete(applicationContext, null)
                val e = FlutterEngine(applicationContext)
                engine = e
                val ch = MethodChannel(e.dartExecutor.binaryMessenger, "livechinese/recognition")
                channel = ch
                ch.setMethodCallHandler { call, result ->
                    when (call.method) {
                        "request" -> result.success(initial)
                        "event" -> { emit(call.arguments as String); result.success(null) }
                        else -> result.notImplemented()
                    }
                }
                e.dartExecutor.executeDartEntrypoint(DartExecutor.DartEntrypoint(loader.findAppBundlePath(), "liveRecognitionEntrypoint"))
            } catch (ex: Exception) {
                emit(org.json.JSONObject().put("type","error").put("message",ex.toString()).toString())
            }
        } else if (msg.what == 4) {
            channel?.invokeMethod("command", msg.data.getString("command"))
        }
        true
    })
    override fun onBind(intent: Intent): IBinder = messenger.binder
    override fun onDestroy() {
        super.onDestroy()
        android.os.Process.killProcess(android.os.Process.myPid())
    }
}
