"""Conservative quality assessment for native METEOR channels."""

def assess_channel(image):
    import numpy as np

    if (
        image.mode != "L"
        or image.width * image.height > 32_000_000
    ):
        return {"status": "unknown"}

    a = np.asarray(image, dtype=np.float32)

    valid = (a > 0) & (a < 255)
    pixels = a[valid]

    if pixels.size < 100:
        return {"status": "unknown"}

    mx = valid[:, 1:] & valid[:, :-1]
    my = valid[1:, :] & valid[:-1, :]

    dx = np.abs(np.diff(a, axis=1))[mx]
    dy = np.abs(np.diff(a, axis=0))[my]

    if min(dx.size, dy.size) < 100:
        return {"status": "unknown"}

    mean = float(pixels.mean())
    p5, p95 = np.percentile(pixels, [5, 95])
    contrast = float(p95 - p5)

    nx = float(dx.mean() / max(contrast, 1))
    ny = float(dy.mean() / max(contrast, 1))

    noise = (
        mean <= 20
        and contrast <= 8
        and nx >= 0.20
        and ny >= 0.20
    )

    return {
        "algorithm": "meteor_channel_quality_v1",
        "status": "noise" if noise else "candidate",
        "mean": round(mean, 4),
        "contrast": round(contrast, 4),
        "noise_x": round(nx, 4),
        "noise_y": round(ny, 4),
        "valid_pixels": int(pixels.size),
    }
