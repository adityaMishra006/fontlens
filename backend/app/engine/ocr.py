"""Text recognition and text-region detection (FR-DT-2, FR-DT-3) with RapidOCR (ONNX, CPU)."""
from __future__ import annotations

import threading

import numpy as np
from PIL import Image

_ocr = None
_lock = threading.RLock()


def _engine():
    global _ocr
    with _lock:
        if _ocr is None:
            from rapidocr_onnxruntime import RapidOCR

            from ..resources import threads
            if threads():  # ONNX Runtime otherwise starts a thread per CPU of the host
                import rapidocr_onnxruntime.utils as rutils
                make = rutils.SessionOptions

                def options():
                    o = make()
                    o.intra_op_num_threads, o.inter_op_num_threads = threads(), 1
                    return o
                rutils.SessionOptions = options
            _ocr = RapidOCR()
            # Default detector input upsizes the short side to 736 px; cap the long side instead
            # (about 2x faster on typical screenshots, same results for text this size).
            pre = getattr(getattr(_ocr, "text_detector", None), "preprocess_op", None)  # missing in other versions
            for op in (pre if isinstance(pre, list) else getattr(pre, "ops", [])):
                if hasattr(op, "limit_side_len"):
                    op.limit_side_len, op.limit_type = 960, "max"
        return _ocr


def available() -> bool:
    try:
        _engine()
        return True
    except Exception:  # noqa: BLE001
        return False


def read_lines(img: Image.Image, min_conf: float = 0.5) -> list[dict]:
    """Returns text lines, top to bottom: [{bbox: [x0, y0, x1, y1], text, confidence}]."""
    arr = np.asarray(img.convert("RGB"))
    with _lock:  # the ONNX session is not re-entrant
        result, _ = _engine()(arr)
    boxes = []
    for quad, text, conf in result or []:
        if float(conf) < min_conf or not text.strip():
            continue
        xs, ys = [p[0] for p in quad], [p[1] for p in quad]
        boxes.append({"bbox": [min(xs), min(ys), max(xs), max(ys)], "text": text.strip(), "confidence": float(conf)})
    return merge_words(boxes)


def merge_words(boxes: list[dict]) -> list[dict]:
    """Joins word boxes that sit on the same line and are close together."""
    boxes = sorted(boxes, key=lambda b: ((b["bbox"][1] + b["bbox"][3]) / 2, b["bbox"][0]))
    lines: list[dict] = []
    for b in boxes:
        x0, y0, x1, y1 = b["bbox"]
        h = y1 - y0
        for ln in lines:
            lx0, ly0, lx1, ly1 = ln["bbox"]
            lh = ly1 - ly0
            overlap = min(y1, ly1) - max(y0, ly0)
            gap = max(x0 - lx1, lx0 - x1)  # horizontal distance, whichever side
            if overlap > 0.5 * min(h, lh) and -0.5 * h < gap < 1.5 * max(h, lh) and 0.6 < h / max(lh, 1) < 1.6:
                ln["bbox"] = [min(x0, lx0), min(y0, ly0), max(x1, lx1), max(y1, ly1)]
                ln["text"] = f'{ln["text"]} {b["text"]}' if x0 >= lx0 else f'{b["text"]} {ln["text"]}'
                ln["confidence"] = min(ln["confidence"], b["confidence"])
                break
        else:
            lines.append({**b, "bbox": list(b["bbox"])})
    for ln in lines:
        ln["bbox"] = [int(round(v)) for v in ln["bbox"]]
    return sorted(lines, key=lambda ln: (ln["bbox"][1], ln["bbox"][0]))


def group_regions(lines: list[dict], max_regions: int = 5) -> list[dict]:
    """Groups lines into regions: consecutive lines of similar height and alignment form one
    block (likely one font). The largest regions come first."""
    regions: list[dict] = []
    for ln in lines:
        x0, y0, x1, y1 = ln["bbox"]
        h = y1 - y0
        last = regions[-1] if regions else None
        if last:
            lh = last["line_h"]
            lx0, ly0, lx1, ly1 = last["bbox"]
            if 0.8 < h / lh < 1.25 and 0 <= y0 - ly1 < 1.2 * lh and min(x1, lx1) - max(x0, lx0) > 0:
                last["bbox"] = [min(x0, lx0), ly0, max(x1, lx1), max(y1, ly1)]
                last["text"] += "\n" + ln["text"]
                last["lines"] += 1
                continue
        regions.append({"bbox": [x0, y0, x1, y1], "text": ln["text"], "line_h": h, "lines": 1,
                        "confidence": ln["confidence"]})
    regions.sort(key=lambda r: -(r["line_h"] * (r["bbox"][2] - r["bbox"][0])))
    return regions[:max_regions]
