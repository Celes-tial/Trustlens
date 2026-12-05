"""Child process that reads QR codes from raw grey pixels. ``python -m sourceroot.security.qr_worker``

The parent has already decoded and size-checked the image with Pillow and sends only the grey pixels, so this process
never parses an image file format, only runs OpenCV's QR detector over a buffer. It prints ONE JSON line and exits 0
for every expected outcome. A crash, a hang or garbage output is the parent's problem to translate (it enforces a
timeout), which keeps a pathological picture from taking the worker down. Nothing here touches the network.

stdin:  one JSON line ``{"width": w, "height": h, "max": n}`` then ``w*h`` bytes (8-bit grey, row major)
stdout: ``{"status": "ok", "payloads": [...], "total": n, "undecoded": k}`` or ``{"status": "...", "error": "..."}``
"""

from __future__ import annotations

import json
import sys


def _emit(payload: dict) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0


def main() -> int:
    try:
        meta = json.loads(sys.stdin.buffer.readline() or b"{}")
        width, height, limit = int(meta["width"]), int(meta["height"]), max(1, int(meta.get("max", 8)))
        if not (1 <= width <= 8192 and 1 <= height <= 8192):
            return _emit({"status": "error", "error": "bad dimensions"})
        raw = sys.stdin.buffer.read(width * height)
        if len(raw) != width * height:
            return _emit({"status": "error", "error": "short pixel buffer"})
    except Exception as exc:                                       # noqa: BLE001
        return _emit({"status": "error", "error": f"bad request: {type(exc).__name__}"})
    try:
        import cv2
        import numpy as np
    except Exception:                                              # noqa: BLE001
        return _emit({"status": "library_missing", "error": "opencv is not installed"})

    image = np.frombuffer(raw, dtype=np.uint8).reshape(height, width)
    payloads: list[str] = []
    undecoded = 0

    def scan(array) -> None:
        nonlocal undecoded
        detector = cv2.QRCodeDetector()
        try:
            found, info, points, _ = detector.detectAndDecodeMulti(array)
        except Exception:                                          # noqa: BLE001 - one bad attempt is not a failure
            return
        if points is None:
            return
        decoded = [text for text in (info or ()) if text]
        undecoded = max(undecoded, len(points) - len(decoded))
        for text in decoded:
            if text not in payloads:
                payloads.append(text)

    # A few cheap variants, stopping at the first that reads something: as is, enlarged, then inverted.
    scan(image)
    if not payloads and max(width, height) <= 1200:
        scan(cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC))
    if not payloads:
        scan(cv2.bitwise_not(image))
    return _emit({
        "status": "ok", "payloads": payloads[:limit], "total": len(payloads), "undecoded": 0 if payloads else undecoded,
    })


if __name__ == "__main__":
    sys.exit(main())
