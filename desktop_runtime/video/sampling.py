"""在局部画面定位实色字幕条，沿相对两边的匹配方向续接背景，并跟踪邻帧位移。"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Plate:
    x: int
    y: int
    w: int
    h: int

    @property
    def region(self) -> tuple[slice, slice]:
        return slice(self.y, self.y + self.h), slice(self.x, self.x + self.w)


def detect_plate(frame: np.ndarray, rect: Plate) -> Plate | None:
    """找一对反向的长直边。只在两边同色且中间有反色笔画时收紧 OCR 框。"""
    height, width = frame.shape[:2]
    x0 = max(0, rect.x - max(8, rect.w // 10))
    y0 = max(0, rect.y - max(8, rect.h // 3))
    roi = frame[y0:rect.y + rect.h + rect.h // 3, x0:rect.x + rect.w + rect.w // 10]
    if min(roi.shape[:2]) < 10 or rect.w < rect.h * 1.4:
        return None
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    # 实色边缘经压缩可能展开为两行，比较相隔两像素的内外亮度。
    delta = gray[2:].astype(np.int16) - gray[:-2]
    center = rect.y + rect.h // 2 - y0
    if not 0 < center < len(delta):
        return None
    for bright in (True, False):
        flat = gray > 222 if bright else gray < 40
        steps = delta if bright else -delta
        entering = (steps > 20) & flat[2:]
        leaving = (steps < -20) & flat[:-2]
        top = int(np.argmax(entering[:center].sum(axis=1)))
        bottom = center + int(np.argmax(leaving[center:].sum(axis=1)))
        if not max(7, rect.h * 0.25) <= bottom - top <= rect.h * 1.45:
            continue
        both = entering[top] & leaving[bottom]
        if np.count_nonzero(both) < rect.w * 0.32:
            continue
        # 细化两端，剔除孤立的背景亮点。
        support = cv2.blur(both[None, :].astype(np.float32), (7, 1))[0]
        xs = np.flatnonzero(support > 0.42)
        if not len(xs):
            continue
        left, right = int(xs[0]), int(xs[-1]) + 1
        # 白底遇白线时上下边界会缺一截，沿竖边再找一次。
        side = gray[top + 2:bottom].astype(np.int16)
        side_diff = side[:, 2:] - side[:, :-2]
        if not bright:
            side_diff = -side_diff
        side_in = np.flatnonzero((side_diff > 18).mean(0) > 0.55)
        side_out = np.flatnonzero((side_diff < -18).mean(0) > 0.55)
        if len(side_in) and np.mean(flat[top+2:bottom, side_in[0]+2]) > 0.7:
            left = min(left, int(side_in[0]) + 1)
        if len(side_out) and np.mean(flat[top+2:bottom, side_out[-1]]) > 0.7:
            right = max(right, int(side_out[-1]) + 2)
        # 雪地等浅色背景会吞掉白底的部分直边，不能丢下端部仍清晰可见的笔画。
        ink_cols = (side < 75 if bright else side > 185).mean(axis=0)
        ends = np.flatnonzero((ink_cols > 0.075) & (ink_cols < 0.78) &
                             (flat[top+2:bottom].mean(axis=0) > 0.2))
        if len(ends) and right - left < rect.w * 0.8:
            inset = (bottom - top) // 6
            if ends[0] < left:
                left = max(0, int(ends[0]) - inset)
            if ends[-1] > right:
                right = min(gray.shape[1], int(ends[-1]) + inset)
        interior = gray[top + 2:bottom, left:right]
        ink = interior < 100 if bright else interior > 150
        if np.mean(ink) < 0.025 or np.mean(flat[top + 2:bottom, left:right]) < 0.35:
            continue
        pad = max(3, min(10, round((bottom - top) * 0.105)))
        left = max(0, x0 + left - pad)
        right = min(width, x0 + right + pad)
        top = max(0, y0 + top + 1 - pad)
        bottom = min(height, y0 + bottom + 1 + pad)
        return Plate(left, top, right - left, bottom - top)
    return None


@dataclass
class _Direction:
    sideways: bool
    shift: int
    cost: float
    first: np.ndarray
    last: np.ndarray
    margin: int


def _match_edges(frame: np.ndarray, rect: Plate, sideways: bool) -> _Direction | None:
    """把两条边的颜色序列平移匹配，偏移量决定穿过遮挡区的斜率。"""
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    if sideways:
        frame = frame.swapaxes(0, 1)
        x, y, w, h = y, x, h, w
    depth = min(6, y, frame.shape[0] - y - h)
    if depth < 2:
        return None
    margin = min(x, frame.shape[1] - x - w, int(min(w * 0.8, h * 1.2)))
    strip = slice(x - margin, x + w + margin)
    first = frame[y-depth:y, strip].mean(axis=0, dtype=np.float32)
    last = frame[y+h:y+h+depth, strip].mean(axis=0, dtype=np.float32)
    # 在洞的中心截面匹配，保留两侧超出字幕宽度的斜线端点。
    shifts = np.arange(-margin, margin + 1, dtype=np.int32)
    sample = np.arange(0, w, max(1, w // 100), dtype=np.int32) + margin
    lo = sample[None, :] - shifts[:, None] // 2
    hi = lo + shifts[:, None]
    diff = np.abs(first[lo] - last[hi]).mean(axis=2)
    costs = np.minimum(diff, 65).mean(axis=1) + np.abs(shifts) * 1.5 / max(1, margin)
    best = int(costs.argmin())
    if costs[best] > (24 if sideways else 14) or costs[margin] < costs[best] + 1.2:
        best = margin
    return _Direction(sideways, int(shifts[best]), float(costs[best]), first, last, margin)


def _crosses_plate(vertical: _Direction, lateral: _Direction) -> bool:
    """两侧是背景、上下是同一前景时，横向平涂会把鞋子等主体从中截断。"""
    side_color = np.median(np.concatenate((lateral.first, lateral.last)), axis=0)
    m = vertical.margin
    section = slice(m, -m if m else None)
    above = vertical.first[section] - side_color
    below = vertical.last[section] - side_color
    # 阴影有时只在红、绿通道可见。比较一段连续的色块，排除散落的高反差颗粒。
    above = cv2.blur(above[None], (15, 1))[0]
    below = cv2.blur(below[None], (15, 1))[0]
    common = (above * below > 0) & (np.minimum(np.abs(above), np.abs(below)) > 32)
    return bool(np.mean(common.any(axis=1)) > 0.15)


def directional_fill(frame: np.ndarray, rect: Plate) -> tuple[np.ndarray, float]:
    """优先沿连续边缘修补。方向不明时取短边，避免把远处的色块拖过整个画面。"""
    vertical = _match_edges(frame, rect, False)
    lateral = _match_edges(frame, rect, True)
    if lateral and (not vertical or (lateral.cost < 24 and lateral.cost + 1 < vertical.cost
                                     and not _crosses_plate(vertical, lateral))):
        axis = lateral
    elif vertical:
        axis = vertical
    else:
        # 贴边时只使用存在的那一侧，不能从框内采样。
        x, y, w, h = rect.x, rect.y, rect.w, rect.h
        for band in (frame[max(0, y-4):y, x:x+w], frame[y+h:y+h+4, x:x+w],
                     frame[y:y+h, max(0, x-4):x], frame[y:y+h, x+w:x+w+4]):
            if band.size:
                return cv2.resize(band, (w, h)), 255.0
        return np.zeros((h, w, 3), np.uint8), 255.0

    w, h = (rect.h, rect.w) if axis.sideways else (rect.w, rect.h)
    t = (np.arange(h, dtype=np.float32)[:, None] + 0.5) / h
    x = np.arange(w, dtype=np.float32)[None, :] + axis.margin
    a = x - t * axis.shift
    b = a + axis.shift
    # 远端在画面外时由近端独立填充，边缘色差大时按局部轮廓而非整框均匀混色。
    limit = len(axis.first) - 1
    va = (a >= 0) & (a <= limit)
    vb = (b >= 0) & (b <= limit)
    a = np.clip(a, 0, limit)
    b = np.clip(b, 0, limit)

    def smooth(values: np.ndarray) -> np.ndarray:
        # 单个脏点不能沿取样方向拉成长线。
        row = values[None].astype(np.uint8)
        return cv2.GaussianBlur(cv2.medianBlur(row, 9), (7, 1), 0).astype(np.float32)

    first = cv2.remap(smooth(axis.first), a, np.zeros_like(a), cv2.INTER_LINEAR)
    last = cv2.remap(smooth(axis.last), b, np.zeros_like(b), cv2.INTER_LINEAR)
    weight = np.where(~va, 1.0, np.where(~vb, 0.0, t)).astype(np.float32)[..., None]
    synth = first + (last - first) * weight
    if axis.sideways:
        synth = synth.swapaxes(0, 1)
    return np.ascontiguousarray(np.clip(synth + 0.5, 0, 255), dtype=np.uint8), axis.cost


def extend_texture(frame: np.ndarray, rect: Plate, spatial: np.ndarray) -> np.ndarray:
    """从相邻完整背景带取二维纹理，避免逐列或逐行拉长颗粒。仅用密集纹理，排除孤立前景轮廓。"""
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    if min(w, h) < 18:
        return spatial
    depth = min(h, 144)
    ribbons = [frame[max(0, y-depth):y, x:x+w], frame[y+h:y+h+depth, x:x+w]]
    samples = []
    for band in ribbons:
        if band.shape[0] < depth * 0.6:
            continue
        # 纹理只随同一帧的地面变化，不在视频中逐帧叠入随机噪点。
        side = max(5, min(19, h // 5) | 1)
        delta = cv2.subtract(band, cv2.GaussianBlur(band, (side, side), 0), dtype=cv2.CV_16S)
        magnitude = np.max(np.abs(delta), axis=2)
        density = cv2.blur((magnitude > 10).astype(np.float32), (39, 29))
        weight = cv2.GaussianBlur(np.clip((density - 0.06) / 0.16, 0, 1), (35, 19), 0)
        if float(weight.mean()) < 0.2:
            continue
        # 连续的高对比轮廓可能是鞋底、手或道路分隔线，限制其向洞内传播。
        detail = np.clip(delta, -90, 90).astype(np.float32)
        # 区分散点和贯穿多行的高反差直线。直接平移后者会在地砖或跑道上留下双线。
        ink = (delta.mean(axis=2) < -58).astype(np.uint8)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        spans = np.max(stats[:, 2:4], axis=1)
        selected = (spans > 30) & (stats[:, cv2.CC_STAT_AREA] < 8 * spans)
        selected[0] = False
        if n > 1 and np.any(selected):
            linear = cv2.dilate(selected[labels].astype(np.uint8), np.ones((11, 11), np.uint8))
            # 平移一小块相邻纹理填回去，避免续接一条地砖缝时又多出两条模糊平行带。
            offset = min(30, w // 3)
            clean = detail * (1 - linear[..., None])
            replacement = np.roll(clean, offset, axis=1)
            weight_line = cv2.GaussianBlur(linear.astype(np.float32), (9, 9), 0)[..., None]
            detail += (replacement - detail) * weight_line
        if len(band) != h:
            detail = cv2.resize(detail, (w, h))
            weight = cv2.resize(weight, (w, h))
        samples.append((detail, weight[..., None]))
    if not samples:
        # 双侧都是虚焦背景时保留渐变，避免沿直边复制一条窄色带。
        if min(len(band) for band in ribbons) >= 6 and all(
            cv2.absdiff(band, cv2.GaussianBlur(band, (9, 9), 0)).mean() < 2 for band in ribbons
        ):
            return _smooth_background(frame, rect, spatial)
        return spatial
    detail, weight = samples[-1]
    if len(samples) == 2:
        top, top_weight = samples[0]
        # 靠下的采样通常为完整地面。只在上侧明显更可信时引入其纹理。
        mix = np.clip(top_weight - weight, 0, 1)
        detail = detail * (1 - mix) + top * mix
        weight = np.maximum(weight, top_weight)
    base = cv2.GaussianBlur(spatial, (53, 21), 0).astype(np.float32)
    texture = base + detail
    mix = cv2.GaussianBlur(np.clip(weight[..., 0] * 1.2, 0.7, 1), (21, 21), 0)[..., None]
    return _connect_edges(frame, rect, np.clip(spatial + (texture - spatial) * mix, 0, 255).astype(np.uint8))


def _smooth_background(frame: np.ndarray, rect: Plate, spatial: np.ndarray) -> np.ndarray:
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    margin = min(24, y, frame.shape[0] - y - h)
    extended = frame[y-margin:y+h+margin, x:x+w].copy()
    extended[margin:margin+h] = spatial
    return cv2.GaussianBlur(extended, (31, 49), 0)[margin:margin+h]


def _connect_edges(frame: np.ndarray, rect: Plate, repaired: np.ndarray) -> np.ndarray:
    """只有上下端同时支持同一直线时，才续接被遮挡的接缝。"""
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    depth = min(h, 72, y, frame.shape[0] - y - h)
    if depth < 38:
        return repaired

    def candidates(band, edge):
        gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
        ink = cv2.subtract(cv2.GaussianBlur(gray, (19, 19), 0), gray) > 58
        n, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
        for i in range(1, n):
            _, y0, dw, dh, area = stats[i]
            if (max(dw, dh) < depth * 0.49 or dh < depth * 0.2
                    or min(abs(edge - y0), abs(edge - y0 - dh)) > depth * 0.34 or area > 9 * dh):
                continue
            ys, xs = np.where(labels == i)
            slope, intercept = np.polyfit(ys, xs, 1)
            sx = round(intercept + edge * slope) - x
            if (abs(slope) > 3 or not -4 < sx < w + 4
                    or np.mean(np.abs(xs - (ys * slope + intercept))) / np.hypot(1, slope) > 2.2):
                continue
            yield sx, slope, np.median(band[ys, xs], axis=0).astype(int)

    upper = candidates(frame[y-depth:y], depth)
    lower = list(candidates(frame[y+h:y+h+depth], 0))
    used = []
    for start, slope, top in upper:
        for end, other, bottom in lower:
            if (abs(slope - other) > 0.16 or abs(start + slope * h - end) > 0.22 * h
                    or abs(end - other * h - start) > 0.22 * h or np.max(np.abs(top - bottom)) > 78
                    or any(abs(start - point) < 10 for point in used)):
                continue
            used.append(start)
            color = tuple(int(c) for c in ((top + bottom) / 2))
            cv2.line(repaired, (start, 0), (end, h-1), color, max(1, h // 40), cv2.LINE_AA)
            break
    return repaired


def local_displacements(
    target: np.ndarray,
    donor: np.ndarray,
    rect: Plate,
    blocked: Plate | None,
    distance: int,
) -> list[tuple[int, int, int, int]]:
    """用字幕上下沿的独立小块跟踪局部物体。只采用双向匹配回到原位置的位移。"""
    height = target.shape[0]
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    radius = min(18, max(6, h // 6))
    reach = min(max(h + radius, 48), 14 + distance * 15, 150)
    result = []

    def locate(image: np.ndarray, patch: np.ndarray, cx: int, cy: int) -> tuple[int, int] | None:
        x0 = max(0, cx - reach - radius)
        y0 = max(0, cy - reach - radius)
        search = image[y0:cy+reach+radius, x0:cx+reach+radius]
        scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, peak = cv2.minMaxLoc(scores)
        if score < 0.86:
            return None
        return peak[0] + x0 + radius, peak[1] + y0 + radius

    for cy in (y - radius - 2, y + h + radius + 2):
        if cy < radius or cy + radius > height:
            continue
        for cx in range(x + radius, x + w - radius + 1, max(2 * radius, w // 7)):
            template = target[cy-radius:cy+radius, cx-radius:cx+radius]
            if cv2.meanStdDev(template)[1][0, 0] < 10:
                continue
            match = locate(donor, template, cx, cy)
            if match is None:
                continue
            mx, my = match
            if blocked and (blocked.x - radius < mx < blocked.x + blocked.w + radius and
                            blocked.y - radius < my < blocked.y + blocked.h + radius):
                continue
            if blocked and abs(mx-cx) < 3 and abs(my-cy) < 3:
                continue
            patch = donor[my-radius:my+radius, mx-radius:mx+radius]
            if cv2.norm(patch, template, cv2.NORM_L1) / template.size > 13:
                continue
            back = locate(target, patch, mx, my)
            if back and abs(back[0] - cx) <= 2 and abs(back[1] - cy) <= 2:
                result.append((cx, cy, mx - cx, my - cy))
    return result


def borrow_local_pixels(
    target: np.ndarray, donor: np.ndarray, rect: Plate, valid: np.ndarray,
    matches: list[tuple[int, int, int, int]],
) -> tuple[np.ndarray, np.ndarray] | None:
    """一致的平移可扩展到整条。孤立运动仅修复锚点附近，防止鞋、手等前景拖到背景。"""
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    height, width = target.shape[:2]
    keep = np.zeros((h, w), dtype=bool)
    pixels = np.zeros((h, w, 3), dtype=np.uint8)
    while matches:
        cx, cy, dx, dy = matches.pop()
        group = [(cx, cy)]
        for point in matches.copy():
            if abs(point[2] - dx) <= 1 and abs(point[3] - dy) <= 1:
                group.append(point[:2])
                matches.remove(point)
        # 只在位移有多个分散的锚点支持时把同一向量用于更远处。
        wide = len(group) >= 3 and max(px for px, _ in group) - min(px for px, _ in group) > w * 0.3
        for px, py in group:
            radius = min(48, max(14, h // 2))
            l = max(x, -dx, 0 if wide else px - radius)
            r = min(x + w, width - dx, width if wide else px + radius)
            t = max(y, -dy, 0 if wide else py - radius)
            b = min(y + h, height - dy, height if wide else py + radius)
            if l >= r or t >= b:
                continue
            src = np.s_[t+dy:b+dy, l+dx:r+dx]
            dst = np.s_[t-y:b-y, l-x:r-x]
            usable = valid[src] > 0
            pixels[dst][usable] = donor[src][usable]
            keep[dst] |= usable
            if wide:
                break
    if not keep.any():
        return None
    return pixels, keep
