"""Conservative vertical screenshot stitching; reject ambiguous overlaps."""
import numpy as np
from PIL import Image
from .i18n import decimal, tr


def overlap_rows(top, bottom, min_overlap=32, max_error=8.0):
    if top.width != bottom.width:
        raise ValueError(tr("Scrollaufnahmen müssen dieselbe Breite haben."))
    a, b = np.asarray(top.convert("RGB")), np.asarray(bottom.convert("RGB"))
    maximum = min(top.height, bottom.height) - 1
    if maximum < min_overlap:
        raise ValueError(tr("Bilder sind zu klein für eine zuverlässige Überlappung."))
    # Use a thin central band, excluding scrollbar/chrome at left/right edges.
    left, right = top.width // 10, top.width - top.width // 10
    stride = max(1, (right - left) // 160)
    # Whole bytes instead of float32 and no repeated passes: same decisions, about ten times as fast.
    a = np.ascontiguousarray(a[-maximum:, left:right:stride]).reshape(maximum, -1)
    b = np.ascontiguousarray(b[:maximum, left:right:stride]).reshape(maximum, -1)
    # Spread of every column over the last n rows, summed up from the bottom for all n at once.
    upwards, count = a[::-1].astype(np.float64), np.arange(1, maximum + 1, dtype=np.float64)[:, None]
    mean = np.cumsum(upwards, axis=0) / count
    spread = np.sqrt(np.maximum(0, np.cumsum(upwards * upwards, axis=0) / count - mean * mean)).mean(axis=1)
    larger, smaller = np.empty_like(a), np.empty_like(a)
    candidates = []
    for rows in range(min_overlap, maximum + 1):
        # Flat regions have no alignment evidence.
        if spread[rows - 1] < 3:
            continue
        high = np.maximum(a[-rows:], b[:rows], out=larger[:rows])
        low = np.minimum(a[-rows:], b[:rows], out=smaller[:rows])
        error = int(np.subtract(high, low, out=high).sum(dtype=np.uint64)) / high.size
        candidates.append((error, rows))
    if not candidates:
        raise ValueError(tr("Keine eindeutige Überlappung; mehr Bildinhalt überlappen lassen."))
    candidates.sort()
    error, rows = candidates[0]
    if error > max_error:
        raise ValueError(tr("Überlappung nicht zuverlässig (Abweichung {error}). Feste Kopfzeilen ggf. zuschneiden.", error=decimal(f"{error:.1f}")))
    alternatives = [e for e, n in candidates[1:] if abs(n - rows) > 4]
    if alternatives and min(alternatives) <= error + 1:
        raise ValueError(tr("Mehrdeutige Überlappung (wiederholtes Muster). Bilder manuell zuschneiden."))
    return rows


def stitch_vertical(images):
    if len(images) < 2:
        raise ValueError(tr("Mindestens zwei Aufnahmen in Scrollreihenfolge auswählen."))
    result = images[0].convert("RGB")
    previous = result
    for next_image in images[1:]:
        rows = overlap_rows(previous, next_image)
        extra = next_image.height - rows
        if (result.height + extra) * result.width > 150_000_000:
            raise ValueError(tr("Ergebnis überschreitet 150 Megapixel."))
        canvas = Image.new("RGB", (result.width, result.height + extra))
        canvas.paste(result)
        canvas.paste(next_image.crop((0, rows, next_image.width, next_image.height)), (0, result.height))
        result, previous = canvas, next_image
    return result


def scroll_body(image, direction="vertical", header=0, footer=0):
    if direction not in ("vertical", "horizontal"):
        raise ValueError(tr("Unbekannte Scrollrichtung."))
    work = image.transpose(Image.Transpose.TRANSPOSE) if direction == "horizontal" else image
    if header < 0 or footer < 0 or header + footer >= work.height - 32:
        raise ValueError(tr("Feste Leisten lassen zu wenig überlappenden Bildinhalt übrig."))
    return work, work.crop((0, header, work.width, work.height - footer))


def restore_scroll(body, first, last, direction, header, footer):
    first, _ = scroll_body(first, direction, header, footer)
    last, _ = scroll_body(last, direction, header, footer)
    if body.width * (body.height + header + footer) > 150_000_000:
        raise ValueError(tr("Ergebnis überschreitet 150 Megapixel."))
    result = Image.new("RGB", (body.width, body.height + header + footer))
    result.paste(first.crop((0, 0, first.width, header)), (0, 0))
    result.paste(body, (0, header))
    if footer:
        result.paste(last.crop((0, last.height - footer, last.width, last.height)), (0, header + body.height))
    return result.transpose(Image.Transpose.TRANSPOSE) if direction == "horizontal" else result


def stitch_scroll(images, direction="vertical", header=0, footer=0):
    if not images:
        raise ValueError(tr("Keine Scrollbilder vorhanden."))
    bodies = [scroll_body(image, direction, header, footer)[1] for image in images]
    body = stitch_vertical(bodies) if len(bodies) > 1 else bodies[0]
    return restore_scroll(body, images[0], images[-1], direction, header, footer)

