package org.videostreamer.app.camera

import android.Manifest
import android.annotation.SuppressLint
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.MediaStore
import androidx.camera.video.MediaStoreOutputOptions
import androidx.camera.video.Recorder
import androidx.camera.video.Recording
import androidx.camera.video.VideoCapture
import androidx.camera.video.VideoRecordEvent
import androidx.core.content.ContextCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.videostreamer.app.RecordingName

sealed class RecState {
    object Idle : RecState()
    data class Recording(val since: Long) : RecState()
    data class Failed(val message: String) : RecState()
}

class Recorder4k(private val context: Context, private val videoCapture: VideoCapture<Recorder>) {
    private val _state = MutableStateFlow<RecState>(RecState.Idle)
    val state: StateFlow<RecState> = _state
    private var recording: Recording? = null
    /** Display name of the file being written, so a purge never touches it. */
    @Volatile var currentName: String? = null; private set

    fun start(): Result<Unit> {
        if (recording != null) return Result.failure(IllegalStateException("already recording"))
        val name = RecordingName.fileName(System.currentTimeMillis())
        currentName = name
        val values = ContentValues().apply {
            put(MediaStore.Video.Media.DISPLAY_NAME, name)
            put(MediaStore.Video.Media.MIME_TYPE, "video/mp4")
            put(MediaStore.Video.Media.RELATIVE_PATH, "DCIM/VideoStreamer")
        }
        val out = MediaStoreOutputOptions.Builder(context.contentResolver, MediaStore.Video.Media.EXTERNAL_CONTENT_URI)
            .setContentValues(values).build()
        return try {
            val prepared = videoCapture.output.prepareRecording(context, out)
            // The sound is what movie_maker lines the cameras up by (2026-11-25): record the mic when allowed, never fail without it.
            @SuppressLint("MissingPermission")
            val withSound = if (hasMic(context)) prepared.withAudioEnabled() else prepared
            recording = withSound
                .start(ContextCompat.getMainExecutor(context)) { ev ->
                    when (ev) {
                        is VideoRecordEvent.Start -> _state.value = RecState.Recording(System.currentTimeMillis())
                        is VideoRecordEvent.Finalize -> {
                            recording = null; currentName = null
                            _state.value = if (ev.hasError()) RecState.Failed("recording error ${ev.error}") else RecState.Idle
                        }
                        else -> {}
                    }
                }
            Result.success(Unit)
        } catch (e: Exception) {
            _state.value = RecState.Failed(e.message ?: "start failed")
            Result.failure(e)
        }
    }

    fun stop() { recording?.stop() }

    companion object {
        fun hasMic(c: Context) = ContextCompat.checkSelfPermission(c, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
    }
}
