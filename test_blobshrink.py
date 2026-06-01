from io import BytesIO

import pytest
from PIL import Image

import blobshrink


def make_blob(size=(300, 200), color=(120, 60, 30), fmt="JPEG"):
    im = Image.new("RGB", size, color)
    buf = BytesIO()
    im.save(buf, format=fmt)
    return buf.getvalue()


def test_fit_resizes_preserving_ratio():
    blob = make_blob((300, 200))
    out, src, dst = blobshrink.optimize_image(
        blob, max_dim=64, mode="fit", out_format="keep", quality=85,
        fix_orientation=True)
    im = Image.open(BytesIO(out))
    assert max(im.size) == 64           # longest side clamped
    assert im.size == (64, 42) or im.size == (64, 43)  # ratio preserved (~3:2)
    assert src == "JPEG" and dst == "JPEG"


def test_fit_shrinks_bytes():
    blob = make_blob((1000, 1000))
    out, _, _ = blobshrink.optimize_image(
        blob, max_dim=64, mode="fit", out_format="keep", quality=85,
        fix_orientation=True)
    assert len(out) < len(blob)


def test_compress_keeps_dimensions():
    blob = make_blob((300, 200))
    out, _, _ = blobshrink.optimize_image(
        blob, max_dim=64, mode="compress", out_format="keep", quality=50,
        fix_orientation=False)
    assert Image.open(BytesIO(out)).size == (300, 200)


def test_format_conversion_png_to_jpeg():
    blob = make_blob((100, 100), fmt="PNG")
    out, src, dst = blobshrink.optimize_image(
        blob, max_dim=64, mode="fit", out_format="JPEG", quality=85,
        fix_orientation=True)
    assert src == "PNG" and dst == "JPEG"
    assert Image.open(BytesIO(out)).format == "JPEG"


def test_rgba_png_to_jpeg_converts_mode():
    im = Image.new("RGBA", (80, 80), (10, 20, 30, 128))
    buf = BytesIO()
    im.save(buf, format="PNG")
    out, _, _ = blobshrink.optimize_image(
        buf.getvalue(), max_dim=64, mode="fit", out_format="JPEG",
        quality=85, fix_orientation=True)
    assert Image.open(BytesIO(out)).mode == "RGB"


def test_qident_rejects_injection():
    with pytest.raises(ValueError):
        blobshrink.qident("photo; DROP TABLE x")
    assert blobshrink.qident("visitor_id") == "`visitor_id`"
