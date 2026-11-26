package org.videostreamer.app.camera

import android.content.Context
import android.util.Range
import android.util.Size
import androidx.camera.core.Camera
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.video.Quality
import androidx.camera.video.QualitySelector
import androidx.camera.video.Recorder
import androidx.camera.video.VideoCapture
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner

/**
 * Owns the camera use cases. Both are created once and bound once at Start; never rebound while recording
 * (rebinding rebuilds the capture session and would kill the 4K file).
 */
class RigCamera(private val context: Context, private val lifecycleOwner: LifecycleOwner, private val previewSize: Pair<Int, Int> = 1920 to 1080) {
    val recorder: Recorder = Recorder.Builder()
        .setQualitySelector(QualitySelector.from(Quality.UHD))
        .setTargetVideoEncodingBitRate(TARGET_BITRATE)
        .build()

    val videoCapture: VideoCapture<Recorder> = VideoCapture.Builder(recorder)
        .setTargetFrameRate(Range(30, 30))
        .build()

    private var provider: ProcessCameraProvider? = null
    @Volatile var camera: Camera? = null
        private set

    /** A very small camera output that feeds the tile photo when there is no live encoder (a phone kept out of the Stream). */
    fun stillsUseCase(stills: StillMaker): ImageAnalysis = ImageAnalysis.Builder()
        .setResolutionSelector(ResolutionSelector.Builder()
            .setAspectRatioStrategy(AspectRatioStrategy.RATIO_16_9_FALLBACK_AUTO_STRATEGY)
            .setResolutionStrategy(ResolutionStrategy(Size(640, 360), ResolutionStrategy.FALLBACK_RULE_CLOSEST_LOWER_THEN_HIGHER)).build())
        .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
        .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_YUV_420_888)
        .build().also { it.setAnalyzer(ContextCompat.getMainExecutor(context), stills) }

    /**
     * Binds the 4K file plus the live 1080p preview, or (no preview) the 4K file alone. Never bind a throw-away preview or the tile-photo
     * analysis beside the 4K file without checking the file afterwards: on the Moto "4K + analysis" is refused ("No supported surface
     * combination") and "4K + a preview nobody reads" binds but records nothing ("recording error 8", no valid data).
     * So the analysis is only tried when [STILLS_BESIDE_4K] is on, and it falls back to the 4K file alone (onNoStills) if refused.
     */
    fun bind(previewSurfaceProvider: Preview.SurfaceProvider?, onError: (String) -> Unit, analysis: androidx.camera.core.UseCase? = null,
             onBound: () -> Unit = {}, onNoStills: () -> Unit = {}) {
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            try {
                val p = future.get()
                provider = p
                fun cases(withAnalysis: Boolean): Array<androidx.camera.core.UseCase> {
                    val c = mutableListOf<androidx.camera.core.UseCase>(videoCapture)
                    if (withAnalysis) analysis?.let { c += it }
                    if (previewSurfaceProvider != null) c += Preview.Builder()
                        .setResolutionSelector(ResolutionSelector.Builder()
                            .setAspectRatioStrategy(AspectRatioStrategy.RATIO_16_9_FALLBACK_AUTO_STRATEGY)
                            .setResolutionStrategy(ResolutionStrategy(Size(previewSize.first, previewSize.second), ResolutionStrategy.FALLBACK_RULE_CLOSEST_LOWER_THEN_HIGHER)).build())
                        .setTargetFrameRate(Range(30, 30))
                        .build().also { it.setSurfaceProvider(previewSurfaceProvider) }
                    return c.toTypedArray()
                }
                p.unbindAll()
                val tryAnalysis = analysis != null && STILLS_BESIDE_4K
                if (analysis != null && !tryAnalysis) onNoStills()
                camera = try { p.bindToLifecycle(lifecycleOwner, CameraSelector.DEFAULT_BACK_CAMERA, *cases(tryAnalysis)) }
                catch (e: IllegalArgumentException) {
                    if (!tryAnalysis) throw e
                    p.unbindAll(); onNoStills()
                    p.bindToLifecycle(lifecycleOwner, CameraSelector.DEFAULT_BACK_CAMERA, *cases(false))
                }
                onBound()
            } catch (e: Exception) {
                onError("camera bind failed: ${e.message}")
            }
        }, ContextCompat.getMainExecutor(context))
    }

    /** What the camera is actually at (after a rebind it is back at 1x until we set it again). */
    fun zoomRatio(): Float? = camera?.cameraInfo?.zoomState?.value?.zoomRatio

    fun zoomRange(): ClosedFloatingPointRange<Float>? =
        camera?.cameraInfo?.zoomState?.value?.let { it.minZoomRatio..it.maxZoomRatio }

    /** Zoom is a capture parameter: no rebind, so the 4K recording is not disturbed. Applies to the file and the stream. */
    fun setZoom(ratio: Float) {
        val r = zoomRange() ?: return
        camera?.cameraControl?.setZoomRatio(org.videostreamer.app.ZoomPolicy.clamp(ratio, r.start, r.endInclusive))
    }

    fun unbind() { provider?.unbindAll() }

    companion object {
        const val TARGET_BITRATE = 50_000_000
        /** Off until it has been tried on a phone that accepts it and its 4K file checked (0.29 broke the Moto's camera with it). */
        const val STILLS_BESIDE_4K = false
    }
}
