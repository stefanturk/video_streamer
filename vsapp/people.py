"""Where the people are in a picture (2026-12-21), for the looks that glow around them (Soft glow, Sparks; see vsapp/looks.py).

Apple's Vision framework finds the people on the Mac itself (VNGeneratePersonSegmentationRequest, nothing to install: pyobjc comes with the engine). Measured on this Mac
(2026-12-21): 2.4 ms of CPU per 480x270 picture at the fast setting, about 4 % of one core at 15 pictures a second. Adapted from itunes_visualizer/people_mask.py, without
OpenCV (the Mac app's Python has numpy and PIL, not cv2).

`mask(rgb)` -> float32 H x W in 0..1 at the picture's own size, or None when Vision cannot run (then the look shows no people and the picture passes unchanged)."""
from typing import Optional

import numpy as np

_NS = None


def _vision():
    global _NS
    if _NS is None:
        try:
            import objc
            ns = {}
            objc.loadBundle("Vision", ns, bundle_path="/System/Library/Frameworks/Vision.framework")
            import Quartz
            ns["Quartz"] = Quartz
            _NS = ns
        except Exception:
            _NS = False
    return _NS or None


def available() -> bool:
    return _vision() is not None


def _cgimage(rgb: np.ndarray):
    import Quartz
    h, w = rgb.shape[:2]
    rgba = np.dstack([rgb, np.full((h, w), 255, np.uint8)]).copy()
    prov = Quartz.CGDataProviderCreateWithCFData(rgba.tobytes())      # (CreateWithData with no release callback never freed the picture: 0.57 MB a call)
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    return Quartz.CGImageCreate(w, h, 8, 32, w * 4, cs, Quartz.kCGImageAlphaNoneSkipLast, prov, None, False, Quartz.kCGRenderingIntentDefault)


def resize(a: np.ndarray, w: int, h: int) -> np.ndarray:
    """A 2-D float array 0..1 to w x h (bilinear), via PIL."""
    from PIL import Image
    im = Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8), "L").resize((w, h), Image.BILINEAR)
    return np.asarray(im, dtype=np.float32) / 255.0


def mask(rgb: np.ndarray, quality: str = "fast") -> Optional[np.ndarray]:
    """People in `rgb` (H x W x 3 uint8) as a soft mask the size of the picture, or None."""
    ns = _vision()
    if ns is None:
        return None
    try:
        import objc
        with objc.autorelease_pool():                  # a thread has no pool of its own: without one every call's Vision objects stayed alive (measured: 159 MB to 2.4 GB in 4000 calls)
            return _mask(ns, rgb, quality)
    except Exception:
        return None


def _mask(ns, rgb: np.ndarray, quality: str) -> Optional[np.ndarray]:
    try:
        req = ns["VNGeneratePersonSegmentationRequest"].alloc().init()
        req.setQualityLevel_({"accurate": 0, "balanced": 1, "fast": 2}[quality])
        req.setOutputPixelFormat_(1278226488)           # kCVPixelFormatType_OneComponent8
        handler = ns["VNImageRequestHandler"].alloc().initWithCGImage_options_(_cgimage(rgb), {})
        res = handler.performRequests_error_([req], None)
        if not (res[0] if isinstance(res, tuple) else res):
            return None
        obs = req.results()
        if not obs:
            return None
        pb = obs[0].pixelBuffer()
        Q = ns["Quartz"]
        Q.CVPixelBufferLockBaseAddress(pb, 1)
        try:
            w, h = Q.CVPixelBufferGetWidth(pb), Q.CVPixelBufferGetHeight(pb)
            bpr = Q.CVPixelBufferGetBytesPerRow(pb)
            base = Q.CVPixelBufferGetBaseAddress(pb)
            raw = bytes(base.as_buffer(bpr * h)) if hasattr(base, "as_buffer") else None
        finally:
            Q.CVPixelBufferUnlockBaseAddress(pb, 1)
        if raw is None:
            return None
        m = np.frombuffer(raw, np.uint8).reshape(h, bpr)[:, :w].astype(np.float32) / 255.0
        return resize(m, rgb.shape[1], rgb.shape[0])
    except Exception:
        return None
