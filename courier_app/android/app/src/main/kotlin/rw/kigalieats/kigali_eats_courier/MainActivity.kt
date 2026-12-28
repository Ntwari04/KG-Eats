package rw.kigalieats.kigali_eats_courier

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

/** Opens the phone's own picker for the website's photo fields (lib/features/site/file_chooser.dart). */
class MainActivity : FlutterActivity() {
    private var pending: MethodChannel.Result? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "ke/files").setMethodCallHandler { call, result ->
            if (call.method == "pickImages") pickImages(call.argument<List<String>>("types"), result)
            else result.notImplemented()
        }
    }

    private fun pickImages(types: List<String>?, result: MethodChannel.Result) {
        pending?.success(emptyList<String>()) // a second request replaces one that never came back
        pending = result
        val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "image/*"
            if (!types.isNullOrEmpty()) putExtra(Intent.EXTRA_MIME_TYPES, types.toTypedArray())
        }
        try {
            startActivityForResult(intent, PICK_IMAGES)
        } catch (e: ActivityNotFoundException) {
            pending = null
            result.success(emptyList<String>())
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode != PICK_IMAGES) {
            super.onActivityResult(requestCode, resultCode, data)
            return
        }
        val chosen = if (resultCode == Activity.RESULT_OK) data?.data?.toString() else null
        pending?.success(listOfNotNull(chosen))
        pending = null
    }

    private companion object {
        const val PICK_IMAGES = 7001
    }
}
