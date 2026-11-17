package org.videostreamer.app.stream

import android.graphics.SurfaceTexture
import android.opengl.EGL14
import android.opengl.EGLConfig
import android.opengl.EGLExt
import android.opengl.GLES11Ext
import android.opengl.GLES20
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import android.view.Surface
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Sits between the camera's Preview output and the stream encoder: camera -> SurfaceTexture -> one textured quad -> encoder
 * input surface. The quad samples the crop window from [animator], which is how the iPad's hold-to-zoom zooms the stream only
 * (the 4K recording is a separate camera output and never passes through here). At 1x it is a straight copy.
 */
class CropRenderer(private val out: Surface, private val w: Int, private val h: Int) {
    val animator = CropAnimator()
    private val thread = HandlerThread("stream-gl").also { it.start() }
    private val handler = Handler(thread.looper)
    private var dpy = EGL14.EGL_NO_DISPLAY
    private var ctx = EGL14.EGL_NO_CONTEXT
    private var eglSurf = EGL14.EGL_NO_SURFACE
    private var prog = 0; private var tex = 0
    private var aPos = 0; private var uTex = 0; private var uWin = 0; private var sTex = 0
    private var st: SurfaceTexture? = null
    @Volatile private var released = false
    private val m = FloatArray(16)
    private var loggedMatrix = false
    private val quad = ByteBuffer.allocateDirect(8 * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
        .apply { put(floatArrayOf(0f, 0f, 1f, 0f, 0f, 1f, 1f, 1f)); position(0) }

    /** What the camera draws into. */
    lateinit var input: Surface
        private set

    /** Builds the pipeline on its own thread; throws if GL is not available (the caller then feeds the encoder directly). */
    fun start(): CropRenderer {
        val done = CountDownLatch(1)
        var err: Throwable? = null
        handler.post { try { setup() } catch (e: Throwable) { err = e }; done.countDown() }
        done.await(3, TimeUnit.SECONDS)
        err?.let { release(); throw it }
        if (!this::input.isInitialized) { release(); throw IllegalStateException("GL setup timed out") }
        return this
    }

    fun crop(cx: Float, cy: Float, scale: Float, rampMs: Long) = animator.set(cx, cy, scale, rampMs, SystemClock.uptimeMillis())

    private fun setup() {
        dpy = EGL14.eglGetDisplay(EGL14.EGL_DEFAULT_DISPLAY)
        val v = IntArray(2)
        check(EGL14.eglInitialize(dpy, v, 0, v, 1)) { "eglInitialize" }
        val attrs = intArrayOf(EGL14.EGL_RED_SIZE, 8, EGL14.EGL_GREEN_SIZE, 8, EGL14.EGL_BLUE_SIZE, 8, EGL14.EGL_ALPHA_SIZE, 8,
            EGL14.EGL_RENDERABLE_TYPE, EGL14.EGL_OPENGL_ES2_BIT, EGL_RECORDABLE_ANDROID, 1, EGL14.EGL_NONE)
        val cfg = arrayOfNulls<EGLConfig>(1); val n = IntArray(1)
        check(EGL14.eglChooseConfig(dpy, attrs, 0, cfg, 0, 1, n, 0) && n[0] > 0) { "no EGL config" }
        ctx = EGL14.eglCreateContext(dpy, cfg[0], EGL14.EGL_NO_CONTEXT, intArrayOf(EGL14.EGL_CONTEXT_CLIENT_VERSION, 2, EGL14.EGL_NONE), 0)
        check(ctx != EGL14.EGL_NO_CONTEXT) { "eglCreateContext" }
        eglSurf = EGL14.eglCreateWindowSurface(dpy, cfg[0], out, intArrayOf(EGL14.EGL_NONE), 0)
        check(eglSurf != EGL14.EGL_NO_SURFACE) { "eglCreateWindowSurface" }
        check(EGL14.eglMakeCurrent(dpy, eglSurf, eglSurf, ctx)) { "eglMakeCurrent" }
        prog = program(VS, FS)
        aPos = GLES20.glGetAttribLocation(prog, "aPos"); uTex = GLES20.glGetUniformLocation(prog, "uTex")
        uWin = GLES20.glGetUniformLocation(prog, "uWin"); sTex = GLES20.glGetUniformLocation(prog, "sTex")
        val t = IntArray(1); GLES20.glGenTextures(1, t, 0); tex = t[0]
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, tex)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
        val s = SurfaceTexture(tex).apply { setDefaultBufferSize(w, h); setOnFrameAvailableListener({ draw() }, handler) }
        st = s
        input = Surface(s)
        Log.i(TAG, "crop renderer ready ${w}x$h")
    }

    private fun draw() {
        val s = st ?: return
        if (released) return
        try {
            s.updateTexImage(); s.getTransformMatrix(m)
            if (!loggedMatrix) { loggedMatrix = true; Log.i(TAG, "camera transform (ignored): ${m.joinToString(",") { "%.2f".format(it) }}") }
            val win = animator.windowAt(SystemClock.uptimeMillis())
            GLES20.glViewport(0, 0, w, h)
            GLES20.glUseProgram(prog)
            GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
            GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, tex)
            GLES20.glUniform1i(sTex, 0)
            GLES20.glUniformMatrix4fv(uTex, 1, false, m, 0)
            GLES20.glUniform4f(uWin, win.left, win.top, win.size, 0f)
            GLES20.glEnableVertexAttribArray(aPos)
            GLES20.glVertexAttribPointer(aPos, 2, GLES20.GL_FLOAT, false, 0, quad)
            GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)
            EGLExt.eglPresentationTimeANDROID(dpy, eglSurf, s.timestamp)
            EGL14.eglSwapBuffers(dpy, eglSurf)
        } catch (e: Exception) { Log.w(TAG, "crop draw: ${e.message}") }
    }

    /** Stop drawing and free GL; waits so the encoder surface can be released safely afterwards. */
    fun release() {
        if (released) return
        released = true
        val done = CountDownLatch(1)
        handler.post {
            try {
                st?.setOnFrameAvailableListener(null); st?.release(); st = null
                if (this::input.isInitialized) input.release()
                if (dpy != EGL14.EGL_NO_DISPLAY) {
                    EGL14.eglMakeCurrent(dpy, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_CONTEXT)
                    if (eglSurf != EGL14.EGL_NO_SURFACE) EGL14.eglDestroySurface(dpy, eglSurf)
                    if (ctx != EGL14.EGL_NO_CONTEXT) EGL14.eglDestroyContext(dpy, ctx)
                }
            } catch (e: Exception) { Log.w(TAG, "crop release: ${e.message}") }
            done.countDown()
        }
        done.await(2, TimeUnit.SECONDS)
        thread.quitSafely()
    }

    private fun program(vs: String, fs: String): Int {
        fun shader(type: Int, src: String): Int {
            val sh = GLES20.glCreateShader(type)
            GLES20.glShaderSource(sh, src); GLES20.glCompileShader(sh)
            val ok = IntArray(1); GLES20.glGetShaderiv(sh, GLES20.GL_COMPILE_STATUS, ok, 0)
            check(ok[0] != 0) { "shader: " + GLES20.glGetShaderInfoLog(sh) }
            return sh
        }
        val p = GLES20.glCreateProgram()
        GLES20.glAttachShader(p, shader(GLES20.GL_VERTEX_SHADER, vs)); GLES20.glAttachShader(p, shader(GLES20.GL_FRAGMENT_SHADER, fs))
        GLES20.glLinkProgram(p)
        val ok = IntArray(1); GLES20.glGetProgramiv(p, GLES20.GL_LINK_STATUS, ok, 0)
        check(ok[0] != 0) { "link: " + GLES20.glGetProgramInfoLog(p) }
        return p
    }

    companion object {
        const val TAG = "VS"
        private const val EGL_RECORDABLE_ANDROID = 0x3142
        // aPos is a corner of the picture (0,0 = top left). uWin = crop window (left, top, size) in the same units.
        // The buffer is sampled as-is, NOT through the SurfaceTexture matrix: the encoder input surface always ignored the
        // camera's transform, and on the Pixel 8a that matrix carries a 90-degree turn (the stream came out sideways and squashed).
        private const val VS = """
attribute vec2 aPos;
uniform mat4 uTex;
uniform vec4 uWin;
varying highp vec2 vTex;
void main() {
  gl_Position = vec4(aPos.x * 2.0 - 1.0, 1.0 - aPos.y * 2.0, 0.0, 1.0);
  vec2 uv = uWin.xy + aPos * uWin.z;
  vTex = uv;
}"""
        private const val FS = """#extension GL_OES_EGL_image_external : require
precision highp float;
varying highp vec2 vTex;
uniform samplerExternalOES sTex;
void main() { gl_FragColor = texture2D(sTex, vTex); }"""
    }
}
