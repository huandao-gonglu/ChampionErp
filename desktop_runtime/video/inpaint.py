"""基于精准笔画/字幕底条检测、跨帧像素对齐借用与 2D 纹理保真修补的本地视频无痕去字引擎。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import subprocess

from desktop_runtime.operation import check_cancellation
from .tools import binary
from typing import Any

import cv2
import numpy as np

from .sampling import (
    Plate, borrow_local_pixels, detect_plate, directional_fill, extend_texture, local_displacements,
)

__all__ = [
    "collect_inpaint_jobs",
    "inpaint_frame_sequence",
    "inpaint_video_regions",
]

_MAX_ORB_LONG_EDGE = 480
_HALO_MAE_ACCEPT = 22.0
_STATIC_IDENTITY_MAE = 8.0
_STATIC_MASK_REUSE_MAE = 4.5
_DONOR_MAD_REJECT = 34.0


@dataclass
class _PixelJob:
    x: int
    y: int
    w: int
    h: int
    strength: int
    start_sec: float | None
    end_sec: float | None

    def active_at(self, t_sec: float) -> bool:
        if self.start_sec is not None and t_sec + 1e-3 < self.start_sec:
            return False
        if self.end_sec is not None and t_sec + 1e-3 >= self.end_sec:
            return False
        return True

    def near_time(self, t_sec: float, margin_sec: float) -> bool:
        if self.start_sec is not None and t_sec + margin_sec < self.start_sec:
            return False
        if self.end_sec is not None and t_sec - margin_sec > self.end_sec:
            return False
        return True


@dataclass
class _FrameSlot:
    index: int
    t_sec: float
    bgr: np.ndarray
    active_job_indices: tuple[int, ...]
    small_gray: np.ndarray | None = None
    kp_pts: np.ndarray | None = None
    desc: np.ndarray | None = None
    orb_computed: bool = False
    plates: dict[int, Plate | None] = field(default_factory=dict)
    gray: np.ndarray | None = None
    thumbnail: np.ndarray | None = None
    repairs: dict[int, tuple[Plate, np.ndarray]] = field(default_factory=dict)
    starts_clip: bool = False

    def plate(self, idx: int, job: _PixelJob) -> Plate | None:
        if idx not in self.plates:
            self.plates[idx] = detect_plate(self.bgr, Plate(job.x, job.y, job.w, job.h))
        return self.plates[idx]

    def gray_frame(self) -> np.ndarray:
        if self.gray is None:
            self.gray = cv2.cvtColor(self.bgr, cv2.COLOR_BGR2GRAY)
        return self.gray

    def scene(self) -> np.ndarray:
        if self.thumbnail is None:
            self.thumbnail = cv2.resize(self.bgr, (32, 24), interpolation=cv2.INTER_AREA)
        return self.thumbnail


def collect_inpaint_jobs(
    masks: list[dict[str, Any]],
    subtitles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """收集需要走无痕修补（精准笔画/底条抠除 + 跨帧借像素）的区域列表。"""
    jobs: list[dict[str, Any]] = []
    for mask in masks:
        if str(mask.get("style") or "").strip().lower() == "inpaint":
            jobs.append({
                "x": float(mask["x"]),
                "y": float(mask["y"]),
                "w": float(mask["w"]),
                "h": float(mask["h"]),
                "strength": max(1, min(3, int(mask.get("strength", 2)))),
                "start_sec": mask.get("start_sec"),
                "end_sec": mask.get("end_sec"),
            })
    for sub in subtitles:
        if (
            str(sub.get("erase_mode") or "none").strip().lower() == "inpaint"
            and sub.get("x") is not None
            and sub.get("y") is not None
            and sub.get("w") is not None
            and sub.get("h") is not None
        ):
            jobs.append({
                "x": float(sub["x"]),
                "y": float(sub["y"]),
                "w": float(sub["w"]),
                "h": float(sub["h"]),
                "strength": 2,
                "start_sec": sub.get("start_sec"),
                "end_sec": sub.get("end_sec"),
            })
    return jobs


def _to_pixel_jobs(jobs: list[dict[str, Any]], width: int, height: int) -> list[_PixelJob]:
    result: list[_PixelJob] = []
    for item in jobs:
        px = max(0, min(width - 4, int(round(float(item["x"]) * width))))
        py = max(0, min(height - 4, int(round(float(item["y"]) * height))))
        pw = max(4, min(width - px, int(round(float(item["w"]) * width))))
        ph = max(4, min(height - py, int(round(float(item["h"]) * height))))
        result.append(
            _PixelJob(
                x=px,
                y=py,
                w=pw,
                h=ph,
                strength=max(1, min(3, int(item.get("strength", 2)))),
                start_sec=item.get("start_sec"),
                end_sec=item.get("end_sec"),
            )
        )
    return result


def _odd(value: int, *, minimum: int = 3) -> int:
    v = max(minimum, int(value))
    return v if v % 2 == 1 else v + 1


def _inner_rounded_rect_mask(height: int, width: int) -> np.ndarray:
    mask = np.zeros((height, width), dtype=np.uint8)
    mx = max(1, int(round(width * 0.06)))
    my = max(1, int(round(height * 0.08)))
    x1, y1 = mx, my
    x2, y2 = max(x1 + 1, width - mx - 1), max(y1 + 1, height - my - 1)
    cv2.rectangle(mask, (x1, y1), (x2, y2), 255, thickness=-1)
    return mask


def _extract_spatial_stroke_mask(roi_bgr: np.ndarray, strength: int) -> np.ndarray:
    """在裸字无底条区域内精准提取文字笔画像素掩码，保留绝大部分真实背景纹理。"""
    bh, bw = roi_bgr.shape[:2]
    gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
    blur_k = _odd(min(35, max(15, int(round(bh * 0.45)))))
    bg_gray = cv2.GaussianBlur(gray, (blur_k, blur_k), 0)

    dark_diff = bg_gray.astype(np.int16) - gray.astype(np.int16)
    bright_diff = gray.astype(np.int16) - bg_gray.astype(np.int16)
    dark_cand = (dark_diff > 30) & (gray < 105)
    bright_cand = (bright_diff > 30) & (gray > 175)

    lab = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    ab_blur = cv2.GaussianBlur(lab[:, :, 1:3], (blur_k, blur_k), 0)
    chroma_dist = np.linalg.norm(lab[:, :, 1:3] - ab_blur, axis=-1)
    hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
    color_cand = (chroma_dist > 40.0) & (hsv[:, :, 1] > 125)

    border_pad = 2 if min(bh, bw) >= 16 else 0
    inner_slice = (
        slice(border_pad, bh - border_pad) if border_pad else slice(None),
        slice(border_pad, bw - border_pad) if border_pad else slice(None),
    )

    dark_count = int(np.count_nonzero(dark_cand[inner_slice]))
    bright_count = int(np.count_nonzero(bright_cand[inner_slice]))
    color_count = int(np.count_nonzero(color_cand[inner_slice]))

    raw_core = np.zeros((bh, bw), dtype=np.uint8)
    primary_max = max(dark_count, bright_count, color_count)
    if primary_max > 0:
        if dark_count >= primary_max * 0.35:
            raw_core[dark_cand] = 255
        if bright_count >= primary_max * 0.35:
            raw_core[bright_cand] = 255
        if color_count >= primary_max * 0.45:
            raw_core[color_cand] = 255

    if border_pad:
        raw_core[:border_pad, :] = 0
        raw_core[-border_pad:, :] = 0
        raw_core[:, :border_pad] = 0
        raw_core[:, -border_pad:] = 0

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(raw_core, connectivity=8)
    min_area = max(10, int(round(bw * bh * 0.00035)))
    narrow_crack_w = max(16, int(round(bh * 0.34)))
    clean = np.zeros((bh, bw), dtype=np.uint8)
    for lbl in range(1, num_labels):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        cw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        ch = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        top = int(stats[lbl, cv2.CC_STAT_TOP])
        bot = top + ch
        if area < min_area:
            continue
        spans_full_height = top <= border_pad + 1 and bot >= bh - border_pad - 1
        if spans_full_height and cw < narrow_crack_w:
            continue
        clean[labels == lbl] = 255

    dilate_k = {1: 3, 2: 5, 3: 7}.get(strength, 5)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dilate_k, dilate_k))
    stroke_mask = cv2.dilate(clean, kernel)

    coverage = float(np.count_nonzero(stroke_mask)) / max(1, bw * bh)
    if coverage < 0.015:
        return _inner_rounded_rect_mask(bh, bw)
    return stroke_mask


def _detect_subtitle_pill_mask(
    roi_bgr: np.ndarray,
    inner_rect: tuple[int, int, int, int],
    strength: int,
) -> np.ndarray | None:
    """检测剪映/1688 常见的实色字幕底条（白底黑字/黑底白字/彩底字，含外圈 1~2px 深灰边框），返回完整底条掩码。"""
    rh, rw = roi_bgr.shape[:2]
    ix0, iy0, ix1, iy1 = inner_rect
    bh = max(4, iy1 - iy0)

    gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
    blur_k = _odd(min(35, max(15, int(round(bh * 0.45)))))
    bg_gray = cv2.GaussianBlur(gray, (blur_k, blur_k), 0)
    dark_cand = ((bg_gray.astype(np.int16) - gray.astype(np.int16)) > 32) & (gray < 105)
    bright_cand = ((gray.astype(np.int16) - bg_gray.astype(np.int16)) > 32) & (gray > 185)

    inner_dark = np.zeros((rh, rw), dtype=np.uint8)
    inner_bright = np.zeros((rh, rw), dtype=np.uint8)
    inner_dark[iy0:iy1, ix0:ix1][dark_cand[iy0:iy1, ix0:ix1]] = 255
    inner_bright[iy0:iy1, ix0:ix1][bright_cand[iy0:iy1, ix0:ix1]] = 255

    k_outer = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
    k_inner = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))

    # 采样外扩 ROI 上下最外沿作为真实外部背景参考
    top_end = max(3, min(10, iy0 - 2)) if iy0 >= 5 else 0
    bot_start = min(rh - 1, iy1 + max(2, (rh - iy1) // 2)) if (rh - iy1) >= 5 else rh
    outer_chunks: list[np.ndarray] = []
    if top_end > 0:
        outer_chunks.append(roi_bgr[:top_end, :].reshape(-1, 3))
    if bot_start < rh:
        outer_chunks.append(roi_bgr[bot_start:, :].reshape(-1, 3))
    if outer_chunks:
        outer_pts = np.concatenate(outer_chunks, axis=0)
        outer_med = np.median(outer_pts, axis=0)
    else:
        outer_pts = np.empty((0, 3), dtype=np.uint8)
        outer_med = np.array([128.0, 128.0, 128.0], dtype=np.float32)

    gray_f = gray.astype(np.float32)
    loc_mean = cv2.blur(gray_f, (5, 5))
    loc_sq = cv2.blur(gray_f * gray_f, (5, 5))
    loc_std = np.sqrt(np.maximum(0.0, loc_sq - loc_mean * loc_mean))

    min_core_px = max(36, int(round(bh * (ix1 - ix0) * 0.008)))
    for text_core, expect_bright_pill in ((inner_dark, True), (inner_bright, False)):
        if int(np.count_nonzero(text_core)) < min_core_px:
            continue
        ring = cv2.subtract(cv2.dilate(text_core, k_outer), cv2.dilate(text_core, k_inner))
        ring_pts = roi_bgr[ring > 0]
        if len(ring_pts) < 40:
            continue

        pill_color = np.median(ring_pts, axis=0)
        pill_luma = float(0.114 * pill_color[0] + 0.587 * pill_color[1] + 0.299 * pill_color[2])
        if expect_bright_pill and pill_luma < 150.0:
            continue
        if (not expect_bright_pill) and pill_luma > 130.0:
            continue

        ring_dist = np.max(np.abs(ring_pts.astype(np.float32) - pill_color[None, :]), axis=-1)
        uniform_ratio = float(np.mean(ring_dist <= 26.0))
        if uniform_ratio < 0.55:
            continue

        outer_dist = float(np.max(np.abs(outer_med - pill_color)))
        outer_match = (
            float(np.mean(np.max(np.abs(outer_pts.astype(np.float32) - pill_color[None, :]), axis=-1) <= 18.0))
            if len(outer_pts) > 0
            else 0.0
        )
        is_near_white = float(np.min(pill_color)) >= 228.0
        if not (outer_dist >= 16.0 or (is_near_white and outer_match < 0.85)):
            continue

        # 确认存在实色字幕底条：仅连通提取与核心笔画相连的底条区域，避免远处同色背景被误吞
        color_tol = 26.0 if is_near_white else 30.0
        color_match = np.max(np.abs(roi_bgr.astype(np.float32) - pill_color[None, None, :]), axis=-1) <= color_tol
        ys_core = np.where(text_core > 0)[0]
        cy0 = max(0, int(ys_core.min()) - max(14, int(round(bh * 0.28))))
        cy1 = min(rh, int(ys_core.max()) + max(14, int(round(bh * 0.28))))
        vert_band = np.zeros((rh, rw), dtype=bool)
        vert_band[cy0:cy1, :] = True

        if is_near_white:
            # 纯白底条在雪地背景上限制在低纹理平涂区或紧贴笔画区，防止顺白雪蔓延
            cand = ((color_match & ((loc_std < 24.0) | (cv2.dilate(text_core, k_outer) > 0))) | (text_core > 0)) & vert_band
        else:
            cand = (color_match | (text_core > 0)) & vert_band

        num_l, labels, _, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8) * 255, connectivity=8)
        core_labels = set(np.unique(labels[text_core > 0]).tolist()) - {0}
        if not core_labels:
            continue
        pill_comp = np.zeros((rh, rw), dtype=np.uint8)
        for lbl in core_labels:
            pill_comp[labels == lbl] = 255

        # 闭合文字空腔，并适度外扩 5~6px 彻底吃掉剪映底条外圈那 1~2px 深灰/抗锯齿边框
        pill_comp = cv2.morphologyEx(pill_comp, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15)))
        dil_k = {1: 9, 2: 13, 3: 15}.get(strength, 13)
        pill_comp = cv2.dilate(pill_comp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dil_k, dil_k)))
        return pill_comp
    return None


def _pingpong_indices(dist: np.ndarray, span: np.ndarray) -> np.ndarray:
    safe_span = np.maximum(2, span)
    period = 2 * (safe_span - 1)
    rem = np.abs(dist) % period
    return np.where(rem < safe_span, rem, period - rem)


def _texture_aware_pill_fill(roi_bgr: np.ndarray, mask_u8: np.ndarray) -> np.ndarray:
    """全矢量化自适应纹理保真填充：平滑背景零条纹，雪地/水泥/地砖续画 2D 真实颗粒（无 Python 像素循环）。"""
    rh, rw = roi_bgr.shape[:2]
    m = mask_u8 > 0
    if not np.any(m):
        return roi_bgr.copy()

    any_col = np.any(m, axis=0)
    if not np.any(any_col):
        return roi_bgr.copy()

    # 1. 基础结构修补（大图半分辨率跑 Telea 提供低频结构底色，速度提升 6~8 倍，再叠加全分辨率高频颗粒）
    if rh * rw > 32_000 and rw >= 80 and rh >= 40:
        half_w, half_h = max(16, rw // 2), max(16, rh // 2)
        small_bgr = cv2.resize(roi_bgr, (half_w, half_h), interpolation=cv2.INTER_AREA)
        small_mask = cv2.resize(mask_u8, (half_w, half_h), interpolation=cv2.INTER_NEAREST)
        small_inpainted = cv2.inpaint(small_bgr, small_mask, 3, cv2.INPAINT_TELEA)
        base_telea = cv2.resize(small_inpainted, (rw, rh), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    else:
        base_telea = cv2.inpaint(roi_bgr, mask_u8, 4, cv2.INPAINT_TELEA).astype(np.float32)

    roi_f = roi_bgr.astype(np.float32)
    low_freq = cv2.GaussianBlur(base_telea, (11, 11), 0)
    high_freq = np.where(m[..., None], 0.0, roi_f - low_freq)

    # 2. 矢量化提取每列洞上下 10px 干净背景带，水平 1D 平滑消除逐列竖纹
    top_arr = np.where(any_col, np.argmax(m, axis=0), 0)
    bot_arr = np.where(any_col, rh - 1 - np.argmax(m[::-1, :], axis=0), 0)

    offsets = np.arange(1, 11, dtype=np.int32)[:, None]
    xs_row = np.arange(rw, dtype=np.int32)[None, :]
    top_ys = top_arr[None, :] - offsets
    bot_ys = bot_arr[None, :] + offsets
    top_ok = (top_ys >= 0) & any_col[None, :]
    bot_ok = (bot_ys < rh) & any_col[None, :]

    top_band = roi_f[np.clip(top_ys, 0, rh - 1), xs_row]
    bot_band = roi_f[np.clip(bot_ys, 0, rh - 1), xs_row]

    tc = np.sum(top_ok, axis=0)
    bc = np.sum(bot_ok, axis=0)
    top_mean = np.sum(top_band * top_ok[..., None], axis=0) / np.maximum(1, tc)[:, None]
    bot_mean = np.sum(bot_band * bot_ok[..., None], axis=0) / np.maximum(1, bc)[:, None]

    has_t = tc >= 3
    has_b = bc >= 3
    top_col = np.where(has_t[:, None], top_mean, bot_mean).astype(np.float32)
    bot_col = np.where(has_b[:, None], bot_mean, top_mean).astype(np.float32)

    top_var = np.sum(((top_band - top_col[None, ...]) ** 2) * top_ok[..., None], axis=(0, 2)) / np.maximum(1, tc * 3)
    bot_var = np.sum(((bot_band - bot_col[None, ...]) ** 2) * bot_ok[..., None], axis=(0, 2)) / np.maximum(1, bc * 3)
    top_std = np.sqrt(np.maximum(0.0, top_var))
    bot_std = np.sqrt(np.maximum(0.0, bot_var))
    col_std = np.where(has_t & has_b, 0.5 * (top_std + bot_std), np.where(has_t, top_std, bot_std)).astype(np.float32)

    kx = _odd(min(15, max(5, rw // 20)))
    top_smooth = cv2.GaussianBlur(top_col[None, :, :], (kx, 1), 0)[0]
    bot_smooth = cv2.GaussianBlur(bot_col[None, :, :], (kx, 1), 0)[0]
    std_smooth = cv2.GaussianBlur(col_std[None, :], (kx, 1), 0)[0]
    tex_w = np.clip((std_smooth - 4.0) / 14.0, 0.0, 0.90)[None, :, None]

    # 3. 矢量化 2D 乒乓镜像高频纹理叠加 + 平滑结构底色合成（超高洞自动衰减重复纹理，避免搓衣板条纹）
    yy = np.arange(rh, dtype=np.int32)[:, None]
    hole_h = np.maximum(1, bot_arr - top_arr + 1)[None, :]
    t = np.clip((yy - top_arr[None, :] + 1.0) / (hole_h + 1.0), 0.0, 1.0).astype(np.float32)
    height_damp = np.where(hole_h <= 96, 1.0, np.maximum(0.18, 96.0 / hole_h.astype(np.float32)))[..., None]
    eff_tex_w = tex_w * height_damp

    t_span = np.minimum(top_arr, 20)[None, :]
    b_span = np.minimum(rh - 1 - bot_arr, 20)[None, :]
    src_top_y = np.clip(top_arr[None, :] - 1 - _pingpong_indices(yy - top_arr[None, :], t_span), 0, rh - 1)
    src_bot_y = np.clip(bot_arr[None, :] + 1 + _pingpong_indices(bot_arr[None, :] - yy, b_span), 0, rh - 1)

    ht = high_freq[src_top_y, xs_row]
    hb = high_freq[src_bot_y, xs_row]
    ok_t = t_span >= 4
    ok_b = b_span >= 4
    tex = np.where(
        (ok_t & ok_b)[..., None],
        ht * (1.0 - t[..., None]) + hb * t[..., None],
        np.where(ok_b[..., None], hb, np.where(ok_t[..., None], ht, 0.0)),
    )

    telea_ratio = 0.85 - 0.35 * eff_tex_w
    smooth_c = top_smooth[None, :, :] * (1.0 - t[..., None]) + bot_smooth[None, :, :] * t[..., None]
    synth = np.clip(base_telea * telea_ratio + smooth_c * (1.0 - telea_ratio) + tex * eff_tex_w, 0.0, 255.0)

    alpha_mask = cv2.erode(mask_u8, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    alpha = cv2.GaussianBlur(alpha_mask, (5, 5), 0).astype(np.float32)[..., None] / 255.0
    alpha = np.where(m[..., None], np.maximum(alpha, 0.92), alpha)
    out = roi_f * (1.0 - alpha) + synth * alpha
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def _ensure_orb(
    slot: _FrameSlot,
    jobs: list[_PixelJob],
    orb: cv2.ORB,
    small_w: int,
    small_h: int,
    scale_x: float,
    scale_y: float,
) -> None:
    if slot.orb_computed:
        return
    slot.orb_computed = True
    gray = slot.gray_frame()
    if (small_w, small_h) != (gray.shape[1], gray.shape[0]):
        small_gray = cv2.resize(gray, (small_w, small_h), interpolation=cv2.INTER_AREA)
    else:
        small_gray = gray
    slot.small_gray = small_gray

    feat_mask = np.full((small_h, small_w), 255, dtype=np.uint8)
    for j_idx in slot.active_job_indices:
        job = jobs[j_idx]
        pad_x = max(6, int(round(job.w * 0.08 * scale_x)))
        pad_y = max(6, int(round(job.h * 0.35 * scale_y)))
        x1 = max(0, int(round(job.x * scale_x)) - pad_x)
        y1 = max(0, int(round(job.y * scale_y)) - pad_y)
        x2 = min(small_w, int(round((job.x + job.w) * scale_x)) + pad_x)
        y2 = min(small_h, int(round((job.y + job.h) * scale_y)) + pad_y)
        feat_mask[y1:y2, x1:x2] = 0

    keypoints, desc = orb.detectAndCompute(small_gray, feat_mask)
    if desc is not None and len(keypoints) >= 12:
        slot.kp_pts = np.array([kp.pt for kp in keypoints], dtype=np.float32)
        slot.desc = desc
    else:
        slot.kp_pts = None
        slot.desc = None


def _build_valid_mask(width: int, height: int, slot: _FrameSlot, jobs: list[_PixelJob]) -> np.ndarray:
    valid = np.full((height, width), 255, dtype=np.uint8)
    for j_idx in slot.active_job_indices:
        job = jobs[j_idx]
        plate = slot.plate(j_idx, job)
        if plate is not None:
            valid[plate.region] = 0
            # 浅色地面会吞掉字幕底条边缘，供体必须同时避开整个原始识别区。
            valid[job.y:job.y+job.h, job.x:job.x+job.w] = 0
            continue
        # 供体无效区适当外扩，避免供体帧中紧贴字幕的实色白底帽/边框被借到目标帧
        pad_x = max(12, int(round(job.w * 0.05)))
        pad_y = max(8, int(round(job.h * 0.18)))
        x1 = max(0, job.x - pad_x)
        y1 = max(0, job.y - pad_y)
        x2 = min(width, job.x + job.w + pad_x)
        y2 = min(height, job.y + job.h + pad_y)
        valid[y1:y2, x1:x2] = 0
    return valid


def _estimate_homography_full(
    donor: _FrameSlot,
    target: _FrameSlot,
    bf: cv2.BFMatcher,
    scale_x: float,
    scale_y: float,
) -> np.ndarray | None:
    if donor.desc is None or target.desc is None or donor.kp_pts is None or target.kp_pts is None:
        return None
    matches = bf.match(donor.desc, target.desc)
    if len(matches) < 14:
        return None
    matches = sorted(matches, key=lambda m: m.distance)[:90]
    src_pts = np.array([donor.kp_pts[m.queryIdx] for m in matches], dtype=np.float32).reshape(-1, 1, 2)
    dst_pts = np.array([target.kp_pts[m.trainIdx] for m in matches], dtype=np.float32).reshape(-1, 1, 2)
    h_small, inliers = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 3.0)
    if h_small is None or inliers is None:
        return None
    inlier_count = int(np.count_nonzero(inliers))
    if inlier_count < 14 or (inlier_count / max(1, len(matches))) < 0.32:
        return None

    scale_m = np.array([[scale_x, 0.0, 0.0], [0.0, scale_y, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    inv_scale_m = np.array([[1.0 / scale_x, 0.0, 0.0], [0.0, 1.0 / scale_y, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    h_full = inv_scale_m @ h_small.astype(np.float64) @ scale_m
    if abs(h_full[2, 2]) < 1e-6:
        return None
    h_full = h_full / h_full[2, 2]

    det = float(h_full[0, 0] * h_full[1, 1] - h_full[0, 1] * h_full[1, 0])
    if not (0.55 <= det <= 1.85):
        return None
    if abs(h_full[2, 0]) > 1.5e-3 or abs(h_full[2, 1]) > 1.5e-3:
        return None
    return h_full


def _select_donor_slots(
    window: list[_FrameSlot],
    target: _FrameSlot,
    job_idx: int,
    max_donors: int = 8,
) -> list[_FrameSlot]:
    """优先挑选本区域未出现字幕的邻近帧，再均匀采样两侧位移帧供跨帧借像素。"""
    clean_donors: list[_FrameSlot] = []
    other_donors: list[_FrameSlot] = []
    for slot in window:
        if slot.index == target.index:
            continue
        if job_idx not in slot.active_job_indices:
            clean_donors.append(slot)
        else:
            other_donors.append(slot)

    selected: list[_FrameSlot] = []
    if clean_donors:
        clean_donors.sort(key=lambda s: abs(s.index - target.index))
        selected.extend(clean_donors[: min(4, max_donors)])

    rem = max_donors - len(selected)
    if rem > 0 and other_donors:
        left = [s for s in other_donors if s.index < target.index]
        right = [s for s in other_donors if s.index > target.index]
        chosen_ids = {s.index for s in selected}

        def _pick_spaced(side: list[_FrameSlot], count: int) -> list[_FrameSlot]:
            if not side or count <= 0:
                return []
            if len(side) <= count:
                return side
            idxs = np.linspace(0, len(side) - 1, num=count, dtype=int)
            return [side[int(i)] for i in dict.fromkeys(idxs)]

        half = max(1, rem // 2)
        for s in _pick_spaced(left, half) + _pick_spaced(right, rem - half):
            if s.index not in chosen_ids:
                selected.append(s)
                chosen_ids.add(s.index)
    return selected[:max_donors]


def _masked_median_and_mad(
    pix_stack: np.ndarray,
    valid_stack: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """全矢量化定长整数掩码中位数与 MAD（零告警、纯 C 排序）。"""
    counts = np.sum(valid_stack, axis=0)
    has_donor = counts >= 1
    bh, bw = counts.shape
    if not np.any(has_donor):
        empty = np.zeros((bh, bw, 3), dtype=np.uint8)
        return empty, np.zeros((bh, bw), dtype=np.float32), has_donor

    sentinel = np.int16(999)
    work = np.where(valid_stack[..., None], pix_stack.astype(np.int16), sentinel)
    work.sort(axis=0)

    safe_c = np.maximum(1, counts)
    lo = (safe_c - 1) // 2
    hi = safe_c // 2
    yy, xx = np.ogrid[:bh, :bw]
    med_i16 = ((work[lo, yy, xx].astype(np.int32) + work[hi, yy, xx].astype(np.int32) + 1) // 2).astype(np.int16)
    med_u8 = np.where(has_donor[..., None], np.clip(med_i16, 0, 255), 0).astype(np.uint8)

    mad = np.zeros((bh, bw), dtype=np.float32)
    if np.any(counts >= 3):
        abs_dev = np.where(valid_stack[..., None], np.abs(pix_stack.astype(np.int16) - med_i16[None, ...]), sentinel)
        abs_dev.sort(axis=0)
        mad_c = (abs_dev[lo, yy, xx].astype(np.float32) + abs_dev[hi, yy, xx].astype(np.float32)) * 0.5
        mad = np.where(counts >= 3, np.mean(mad_c, axis=-1), 0.0)
    return med_u8, mad, has_donor


def _same_scene_window(window: list[_FrameSlot], target: _FrameSlot) -> list[_FrameSlot]:
    """以相邻帧差分截断搜索。跨镜头后即使下一个场景颜色相似，也不再向外借帧。"""
    center = next(i for i, s in enumerate(window) if s.index == target.index)
    lo = hi = center
    for direction in (-1, 1):
        prev = target.scene()
        for i in range(center + direction, len(window) if direction > 0 else -1, direction):
            if window[i if direction > 0 else i + 1].starts_clip:
                break
            scene = window[i].scene()
            diff = cv2.absdiff(prev, scene)
            if diff.mean() > 32 or np.mean(diff.max(axis=2) > 65) > 0.34:
                break
            if direction > 0:
                hi = i
            else:
                lo = i
            prev = scene
    return window[lo:hi + 1]


def _stable_plate(
    target: _FrameSlot, window: list[_FrameSlot], job_idx: int, job: _PixelJob,
) -> Plate | None:
    plate = target.plate(job_idx, job)
    # 用同一字幕的前后帧消除浅色地面吞掉白底边缘造成的跳动。
    nearby = [s.plate(job_idx, job) for s in window
              if abs(s.index - target.index) <= 10 and job_idx in s.active_job_indices]
    detected = [p for p in nearby if p is not None]
    if len(detected) < 3 or len(detected) * 2 < len(nearby):
        return plate
    bounds = np.array([(p.x, p.y, p.x + p.w, p.y + p.h) for p in detected])
    left, top, right, bottom = np.median(bounds, axis=0).astype(int).tolist()
    if plate is None:
        # 白底与浅色地面重合时可能找不到成对的直边。只在同场景、同句且笔画仍一致时沿用边界。
        if np.max(np.median(np.abs(bounds - [left, top, right, bottom]), axis=0)) > 5:
            return None
        reference = min((s for s in window if job_idx in s.active_job_indices
                         and s.plates.get(job_idx) is not None), key=lambda s: abs(s.index - target.index))
        inset = max(2, (bottom - top) // 7)
        region = np.s_[top+inset:bottom-inset, left+inset:right-inset]
        if cv2.absdiff(target.gray_frame()[region], reference.gray_frame()[region]).mean() > 10:
            return None
        return Plate(left, top, right - left, bottom - top)
    if abs(plate.y - top) > 5 or abs(plate.h - (bottom - top)) > 8:
        return plate
    # 同一手动框可能覆盖多句字幕。只补足轻微缺边，不能拿相邻短句的宽度裁掉当前长句。
    tolerance = max(4, plate.h // 3)
    if not (-2 <= plate.x - left <= tolerance and -2 <= right - (plate.x + plate.w) <= tolerance):
        return plate
    return Plate(left, top, right - left, bottom - top)


def _repair_plate(
    frame: np.ndarray, target: _FrameSlot, window: list[_FrameSlot], jobs: list[_PixelJob],
    job_idx: int, rect: Plate, valid_masks: dict[int, np.ndarray],
) -> None:
    height, width = frame.shape[:2]
    x, y, w, h = rect.x, rect.y, rect.w, rect.h
    spatial, cost = directional_fill(frame, rect)
    if cost > 10:
        spatial = extend_texture(frame, rect, spatial)

    samples, supports = [], []
    usable = np.zeros((h, w), dtype=bool)
    # 先看近帧和未遮挡帧。位移不足时再向远处搜索，累计覆盖足够后即可停止。
    donors = _select_donor_slots(window, target, job_idx, max_donors=10)
    donors.sort(key=lambda s: (job_idx in s.active_job_indices, abs(s.index - target.index)))
    for slot in donors:
        if slot.index not in valid_masks:
            valid_masks[slot.index] = _build_valid_mask(width, height, slot, jobs)
        valid = valid_masks[slot.index]
        blocked = slot.plate(job_idx, jobs[job_idx]) if job_idx in slot.active_job_indices else None
        if job_idx not in slot.active_job_indices:
            # 静止机位可直接利用字幕出现前后的真实背景。
            l, t = max(0, x-16), max(0, y-16)
            region = np.s_[t:y+h+16, l:x+w+16]
            ring = valid[region].copy()
            ring[y-t:y-t+h, x-l:x-l+w] = 0
            difference = cv2.absdiff(target.bgr[region], slot.bgr[region])
            if cv2.countNonZero(ring) > w and np.mean(cv2.mean(difference, mask=ring)[:3]) < _STATIC_IDENTITY_MAE:
                samples.append(slot.bgr[rect.region])
                supports.append(valid[rect.region] > 0)
                if len(supports) >= 3 and np.mean(supports[-1]) > 0.99:
                    break
                continue
        matches = local_displacements(target.gray_frame(), slot.gray_frame(), rect, blocked,
                                      abs(slot.index - target.index))
        if not matches:
            continue
        borrowed = borrow_local_pixels(target.bgr, slot.bgr, rect, valid, matches)
        if borrowed:
            pixels, keep = borrowed
            samples.append(pixels)
            supports.append(keep)
            if len(supports) >= 3 and np.mean(np.sum(supports, axis=0) >= 3) > 0.98:
                break

    if samples:
        stack = np.stack(samples)
        flags = np.stack(supports)
        real, mad, available = _masked_median_and_mad(stack, flags)
        count = flags.sum(axis=0)
        # 两个意见冲突的供体不能简单平均；只有单帧支持时须与空间预测相符。
        diff = cv2.absdiff(real, spatial).max(axis=2)
        residual = np.abs(stack.astype(np.int16) - real[None])
        spread = np.max(np.where(flags[..., None], residual, 0), axis=(0, 3))
        usable = available & (mad < 20) & (
            (count >= 3) | ((count == 2) & (spread < 22)) | ((count == 1) & (diff <= 14))
        )
        alpha = cv2.GaussianBlur(usable.astype(np.float32), (5, 5), 0) * usable
        spatial = np.round(spatial + (real.astype(np.float32) - spatial) * alpha[..., None]).astype(np.uint8)

    # 对稳定区域做限幅时序平滑。真像素、镜头切换、明显运动的边缘不复用上一帧。
    previous = next((s for s in window if s.index == target.index - 1), None)
    if previous and job_idx in previous.repairs:
        prev_rect, last = previous.repairs.pop(job_idx)
        if rect == prev_rect:
            diff = cv2.absdiff(spatial, last).max(axis=2)
            stable = cv2.erode((diff < 14).astype(np.uint8), np.ones((5, 5), np.uint8))
            blend = cv2.addWeighted(spatial, 0.65, last, 0.35, 0)
            cv2.copyTo(blend, stable * (~usable), spatial)
    target.repairs[job_idx] = (rect, spatial)
    # 仅羽化边框外的安全余量，字幕和原底色不能再透出来。
    edge = max(1, min(4, h // 20))
    ramp = np.ones((h, w), np.float32)
    for i in range(edge):
        ramp[i, :] = ramp[-i-1, :] = ramp[:, i] = ramp[:, -i-1] = (i + 1) / (edge + 1)
    frame[rect.region] = np.round(frame[rect.region] * (1 - ramp[..., None]) + spatial * ramp[..., None])


def _inpaint_single_job_on_frame(
    work_bgr: np.ndarray,
    target: _FrameSlot,
    window: list[_FrameSlot],
    jobs: list[_PixelJob],
    job_idx: int,
    *,
    orb: cv2.ORB,
    bf: cv2.BFMatcher,
    small_w: int,
    small_h: int,
    scale_x: float,
    scale_y: float,
    homography_cache: dict[tuple[int, int], np.ndarray | None],
    valid_mask_cache: dict[int, np.ndarray],
    prev_static_state: dict[int, tuple[np.ndarray, np.ndarray, bool]],
) -> None:
    """对当前帧的单个修补区域执行：实色字幕底条识别 + 跨帧借真像素（带防重影校验）+ 2D 纹理/笔画修补。"""
    H, W = work_bgr.shape[:2]
    job = jobs[job_idx]
    bx, by, bw, bh = job.x, job.y, job.w, job.h

    plate = _stable_plate(target, window, job_idx, job)
    if plate is not None:
        _repair_plate(work_bgr, target, window, jobs, job_idx, plate, valid_mask_cache)
        prev_static_state.pop(job_idx, None)
        return

    # 先构建带外扩搜索区的局部贴片，以便完整检测比 OCR 框略宽的实色白底圆角帽及其 1~2px 边框
    ex_x = max(24, int(round(bw * 0.08)))
    ex_y = max(24, int(round(bh * 0.48)))
    ext_x0 = max(0, bx - ex_x)
    ext_y0 = max(0, by - ex_y)
    ext_x1 = min(W, bx + bw + ex_x)
    ext_y1 = min(H, by + bh + ex_y)
    ext_roi = work_bgr[ext_y0:ext_y1, ext_x0:ext_x1]
    inner_rect = (bx - ext_x0, by - ext_y0, bx - ext_x0 + bw, by - ext_y0 + bh)
    pill_mask_ext = _detect_subtitle_pill_mask(ext_roi, inner_rect, job.strength)
    has_pill = pill_mask_ext is not None

    # 若检出实色底条，将有效工作区扩展到完整包住该底条（含左右圆角帽与边框），否则维持原 OCR 框
    if has_pill and pill_mask_ext is not None:
        ys_p, xs_p = np.where(pill_mask_ext > 0)
        if len(xs_p) > 0:
            wbx0 = min(bx, ext_x0 + int(xs_p.min()))
            wby0 = min(by, ext_y0 + int(ys_p.min()))
            wbx1 = max(bx + bw, ext_x0 + int(xs_p.max()) + 1)
            wby1 = max(by + bh, ext_y0 + int(ys_p.max()) + 1)
            bx, by, bw, bh = wbx0, wby0, wbx1 - wbx0, wby1 - wby0

    # 构建带外圈验证环（halo）的局部贴片区域（只 warp 小贴片而非整张 1080p 大图）
    halo = max(14, min(28, int(round(min(bw, bh) * 0.35))))
    px0 = max(0, bx - halo)
    py0 = max(0, by - halo)
    px1 = min(W, bx + bw + halo)
    py1 = min(H, by + bh + halo)
    pw, ph = px1 - px0, py1 - py0
    rx, ry = bx - px0, by - py0

    target_patch = target.bgr[py0:py1, px0:px1]
    orig_patch = work_bgr[py0:py1, px0:px1]
    orig_box = orig_patch[ry : ry + bh, rx : rx + bw]

    halo_ring = np.ones((ph, pw), dtype=bool)
    hx0 = max(0, rx - 3)
    hy0 = max(0, ry - 3)
    hx1 = min(pw, rx + bw + 3)
    hy1 = min(ph, ry + bh + 3)
    halo_ring[hy0:hy1, hx0:hx1] = False
    halo_total = max(1, int(np.count_nonzero(halo_ring)))

    donors = _select_donor_slots(window, target, job_idx, max_donors=8)
    accepted_boxes: list[np.ndarray] = []
    accepted_valids: list[np.ndarray] = []

    translate_m = np.array([[1.0, 0.0, -float(px0)], [0.0, 1.0, -float(py0)], [0.0, 0.0, 1.0]], dtype=np.float64)

    for donor in donors:
        donor_valid_full = valid_mask_cache.get(donor.index)
        if donor_valid_full is None:
            donor_valid_full = _build_valid_mask(W, H, donor, jobs)
            valid_mask_cache[donor.index] = donor_valid_full

        donor_patch_id = donor.bgr[py0:py1, px0:px1]
        donor_valid_id = donor_valid_full[py0:py1, px0:px1]
        id_halo_ok = halo_ring & (donor_valid_id > 200)
        id_halo_count = int(np.count_nonzero(id_halo_ok))
        id_mae = 999.0
        if id_halo_count >= halo_total * 0.25:
            id_mae = float(
                np.mean(
                    np.abs(
                        target_patch[id_halo_ok].astype(np.float32)
                        - donor_patch_id[id_halo_ok].astype(np.float32)
                    )
                )
            )

        if id_mae <= _STATIC_IDENTITY_MAE:
            box_valid = donor_valid_id[ry : ry + bh, rx : rx + bw] > 200
            if np.any(box_valid):
                accepted_boxes.append(donor_patch_id[ry : ry + bh, rx : rx + bw])
                accepted_valids.append(box_valid)
            continue

        pair_key = (donor.index, target.index)
        if pair_key in homography_cache:
            h_full = homography_cache[pair_key]
        else:
            _ensure_orb(target, jobs, orb, small_w, small_h, scale_x, scale_y)
            _ensure_orb(donor, jobs, orb, small_w, small_h, scale_x, scale_y)
            h_full = _estimate_homography_full(donor, target, bf, scale_x, scale_y)
            homography_cache[pair_key] = h_full
        if h_full is None:
            continue

        h_patch = translate_m @ h_full
        warped_patch = cv2.warpPerspective(
            donor.bgr,
            h_patch,
            (pw, ph),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0),
        )
        warped_valid = cv2.warpPerspective(
            donor_valid_full,
            h_patch,
            (pw, ph),
            flags=cv2.INTER_NEAREST,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=0,
        )

        valid_halo = halo_ring & (warped_valid > 200)
        if int(np.count_nonzero(valid_halo)) < halo_total * 0.25:
            continue
        halo_mae = float(
            np.mean(
                np.abs(
                    target_patch[valid_halo].astype(np.float32)
                    - warped_patch[valid_halo].astype(np.float32)
                )
            )
        )
        if halo_mae > _HALO_MAE_ACCEPT:
            continue

        box_valid = warped_valid[ry : ry + bh, rx : rx + bw] > 200
        if np.any(box_valid):
            accepted_boxes.append(warped_patch[ry : ry + bh, rx : rx + bw])
            accepted_valids.append(box_valid)

    # 1. 聚合通过防重影检验的跨帧真像素
    has_donor = np.zeros((bh, bw), dtype=bool)
    borrowed_box: np.ndarray | None = None
    if accepted_boxes:
        valid_stack = np.stack(accepted_valids, axis=0)
        counts = np.sum(valid_stack, axis=0)
        if np.any(counts >= 1):
            pix_stack = np.stack(accepted_boxes, axis=0)
            borrowed_box, mad, has_donor = _masked_median_and_mad(pix_stack, valid_stack)
            has_donor = has_donor & (~((counts >= 3) & (mad > _DONOR_MAD_REJECT)))

    result_patch = orig_patch.copy()
    result_box = result_patch[ry : ry + bh, rx : rx + bw]

    # 2. 对有可靠跨帧真像素的区域：若存在实色底条或强文字差异，精准用真实借回像素替换
    if borrowed_box is not None and np.any(has_donor):
        diff = np.max(np.abs(orig_box.astype(np.int16) - borrowed_box.astype(np.int16)), axis=-1)
        diff_thresh = {1: 28, 2: 22, 3: 17}.get(job.strength, 22)
        diff_core = np.zeros((bh, bw), dtype=np.uint8)
        diff_core[(diff > diff_thresh) & has_donor] = 255

        num_l, lbls, st, _ = cv2.connectedComponentsWithStats(diff_core, connectivity=8)
        diff_clean = np.zeros((bh, bw), dtype=np.uint8)
        for lbl in range(1, num_l):
            if int(st[lbl, cv2.CC_STAT_AREA]) >= 10:
                diff_clean[lbls == lbl] = 255

        dil_k = {1: 3, 2: 5, 3: 7}.get(job.strength, 5)
        if has_pill:
            dil_k = max(dil_k, 9)
        k_el = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dil_k, dil_k))
        temporal_mask = cv2.dilate(diff_clean, k_el)

        if has_pill and pill_mask_ext is not None:
            # 将完整实色底条掩码映射到 box 坐标并与时序掩码并集，确保白底边线与文字一起换回真像素
            pm_full = np.zeros((H, W), dtype=np.uint8)
            pm_full[ext_y0:ext_y1, ext_x0:ext_x1] = pill_mask_ext
            temporal_mask = cv2.bitwise_or(temporal_mask, pm_full[by : by + bh, bx : bx + bw])

        covered_count = max(1, int(np.count_nonzero(has_donor)))
        if float(np.count_nonzero(temporal_mask & (has_donor.astype(np.uint8) * 255))) / covered_count < 0.015:
            temporal_mask = _inner_rounded_rect_mask(bh, bw)

        temporal_mask[~has_donor] = 0
        alpha = cv2.GaussianBlur(temporal_mask, (3, 3), 0).astype(np.float32)[..., None] / 255.0
        blended = orig_box.astype(np.float32) * (1.0 - alpha) + borrowed_box.astype(np.float32) * alpha
        result_box[:] = np.clip(np.round(blended), 0, 255).astype(np.uint8)

    # 3. 未能借到跨帧真像素的区域：
    #    - 检出实色字幕底条 -> 完整抹除底条 + 2D 无竖纹纹理保真填充（利用带上下干净背景的 result_patch！）
    #    - 裸字无底条 -> 精准笔画抠除 + OpenCV Telea（保留 >50% 原背景像素不动）
    uncovered = ~has_donor
    if np.any(uncovered):
        if has_pill and pill_mask_ext is not None:
            pm_full = np.zeros((H, W), dtype=np.uint8)
            pm_full[ext_y0:ext_y1, ext_x0:ext_x1] = pill_mask_ext
            patch_mask = pm_full[py0:py1, px0:px1].copy()
            # 已经由跨帧真像素修好的区域不再覆写
            donor_patch_mask = np.zeros((ph, pw), dtype=bool)
            donor_patch_mask[ry : ry + bh, rx : rx + bw] = has_donor
            patch_mask[donor_patch_mask] = 0
            if np.any(patch_mask):
                result_patch[:] = _texture_aware_pill_fill(result_patch, patch_mask)
            prev_static_state.pop(job_idx, None)
        else:
            spatial_mask = _extract_spatial_stroke_mask(result_box, job.strength)
            spatial_mask[~uncovered] = 0

            prev = prev_static_state.get(job_idx)
            if prev is not None and not prev[2] and prev[0].shape == orig_box.shape:
                prev_box, prev_mask, _ = prev
                bg_ref = (spatial_mask == 0) & uncovered
                if int(np.count_nonzero(bg_ref)) >= 20:
                    box_mae = float(
                        np.mean(
                            np.abs(
                                orig_box[bg_ref].astype(np.float32)
                                - prev_box[bg_ref].astype(np.float32)
                            )
                        )
                    )
                    if box_mae <= _STATIC_MASK_REUSE_MAE:
                        spatial_mask = cv2.bitwise_or(spatial_mask, prev_mask)
                        spatial_mask[~uncovered] = 0

            prev_static_state[job_idx] = (orig_box.copy(), spatial_mask.copy(), False)
            if np.any(spatial_mask):
                radius = {1: 2, 2: 3, 3: 4}.get(job.strength, 3)
                result_box[:] = cv2.inpaint(result_box, spatial_mask, inpaintRadius=radius, flags=cv2.INPAINT_TELEA)
    else:
        prev_static_state.pop(job_idx, None)

    work_bgr[py0:py1, px0:px1] = result_patch


def inpaint_frame_sequence(
    frames: list[np.ndarray],
    jobs: list[dict[str, Any]],
    *,
    fps: float = 25.0,
    joins: frozenset[int] = frozenset(),
) -> list[np.ndarray]:
    """对内存中的 BGR 帧序列执行精准笔画/底条抠除与跨帧借像素修补。"""
    if not frames or not jobs:
        return [f.copy() for f in frames]
    height, width = frames[0].shape[:2]
    pixel_jobs = _to_pixel_jobs(jobs, width, height)
    if not pixel_jobs:
        return [f.copy() for f in frames]

    safe_fps = fps if fps > 0 else 25.0
    w_half = 18 if width * height > 1280 * 720 else 24
    scale = min(1.0, float(_MAX_ORB_LONG_EDGE) / float(max(width, height)))
    small_w = max(64, int(round(width * scale)))
    small_h = max(64, int(round(height * scale)))
    scale_x = small_w / float(width)
    scale_y = small_h / float(height)

    orb = cv2.ORB_create(nfeatures=600)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    homography_cache: dict[tuple[int, int], np.ndarray | None] = {}
    valid_mask_cache: dict[int, np.ndarray] = {}
    prev_static_state: dict[int, tuple[np.ndarray, np.ndarray, bool]] = {}

    slots: list[_FrameSlot] = []
    for idx, bgr in enumerate(frames):
        t_sec = idx / safe_fps
        active = tuple(j for j, pj in enumerate(pixel_jobs) if pj.active_at(t_sec))
        slots.append(_FrameSlot(index=idx, t_sec=t_sec, bgr=bgr, active_job_indices=active, starts_clip=idx in joins))

    outputs: list[np.ndarray] = []
    for idx, target in enumerate(slots):
        if not target.active_job_indices:
            outputs.append(target.bgr.copy())
            continue
        lo = max(0, idx - w_half)
        hi = min(len(slots), idx + w_half + 1)
        window = _same_scene_window(slots[lo:hi], target)
        if window[0].index == idx:
            prev_static_state.clear()
        work_bgr = target.bgr.copy()
        for job_idx in target.active_job_indices:
            _inpaint_single_job_on_frame(
                work_bgr,
                target,
                window,
                pixel_jobs,
                job_idx,
                orb=orb,
                bf=bf,
                small_w=small_w,
                small_h=small_h,
                scale_x=scale_x,
                scale_y=scale_y,
                homography_cache=homography_cache,
                valid_mask_cache=valid_mask_cache,
                prev_static_state=prev_static_state,
            )
        outputs.append(work_bgr)
    return outputs


def _read_exact(stream: Any, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        piece = stream.read(remaining)
        if not piece:
            break
        chunks.append(piece)
        remaining -= len(piece)
    return b"".join(chunks)


def inpaint_video_regions(
    source_path: Path,
    dest_path: Path,
    *,
    width: int,
    height: int,
    fps: float,
    jobs: list[dict[str, Any]],
    tmp_dir: Path,
    input_filter: str = "",
    joins: frozenset[int] = frozenset(),
) -> None:
    """流式解码视频，在滑动时间窗内执行精准笔画/底条抠除 + 跨帧借像素修补并输出视觉无损中间 MP4。"""
    pixel_jobs = _to_pixel_jobs(jobs, width, height)
    if not pixel_jobs:
        raise ValueError("缺少有效的无痕修补区域")

    safe_fps = fps if 1.0 <= fps <= 60.0 else 25.0
    frame_bytes = width * height * 3
    w_half = 18 if width * height > 1280 * 720 else 24
    margin_sec = (w_half + 2) / safe_fps

    scale = min(1.0, float(_MAX_ORB_LONG_EDGE) / float(max(width, height)))
    small_w = max(64, int(round(width * scale)))
    small_h = max(64, int(round(height * scale)))
    scale_x = small_w / float(width)
    scale_y = small_h / float(height)

    orb = cv2.ORB_create(nfeatures=600)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    homography_cache: dict[tuple[int, int], np.ndarray | None] = {}
    valid_mask_cache: dict[int, np.ndarray] = {}
    prev_static_state: dict[int, tuple[np.ndarray, np.ndarray, bool]] = {}

    dec_err_path = tmp_dir / "inpaint_dec.err"
    enc_err_path = tmp_dir / "inpaint_enc.err"

    # 有剪辑时只把保留帧送入修补窗口，遮罩时段与成片共用同一时间轴。
    frame_filter = input_filter or f"fps={safe_fps:.6f}"
    dec_cmd = [
        binary("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
        "-f", "mov", "-i", str(source_path),
        "-vf", f"{frame_filter},scale={width}:{height}",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
    ]
    enc_cmd = [
        binary("ffmpeg"), "-nostdin", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{width}x{height}",
        "-r", f"{safe_fps:.6f}",
        "-i", "pipe:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", "veryfast", "-crf", "14",
        "-an", "-y", str(dest_path),
    ]

    ring: deque[_FrameSlot] = deque()
    next_emit_idx = 0

    def _prune_caches(min_keep_idx: int) -> None:
        stale_v = [k for k in valid_mask_cache if k < min_keep_idx]
        for k in stale_v:
            valid_mask_cache.pop(k, None)
        stale_h = [k for k in homography_cache if k[0] < min_keep_idx or k[1] < min_keep_idx]
        for k in stale_h:
            homography_cache.pop(k, None)

    def _emit_slot(slot: _FrameSlot, enc_stdin: Any) -> None:
        if not slot.active_job_indices:
            enc_stdin.write(slot.bgr.tobytes())
            return
        window = _same_scene_window(list(ring), slot)
        if window[0].index == slot.index:
            prev_static_state.clear()
        work_bgr = slot.bgr.copy()
        for job_idx in slot.active_job_indices:
            _inpaint_single_job_on_frame(
                work_bgr,
                slot,
                window,
                pixel_jobs,
                job_idx,
                orb=orb,
                bf=bf,
                small_w=small_w,
                small_h=small_h,
                scale_x=scale_x,
                scale_y=scale_y,
                homography_cache=homography_cache,
                valid_mask_cache=valid_mask_cache,
                prev_static_state=prev_static_state,
            )
        enc_stdin.write(work_bgr.tobytes())

    with dec_err_path.open("wb") as dec_err, enc_err_path.open("wb") as enc_err:
        dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=dec_err)
        enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=enc_err)
        try:
            assert dec.stdout is not None and enc.stdin is not None
            frame_idx = 0
            while True:
                check_cancellation()
                raw = _read_exact(dec.stdout, frame_bytes)
                if len(raw) < frame_bytes:
                    break
                t_sec = frame_idx / safe_fps
                active = tuple(j for j, pj in enumerate(pixel_jobs) if pj.active_at(t_sec))
                near_any = bool(active) or any(pj.near_time(t_sec, margin_sec) for pj in pixel_jobs)

                if not near_any and not ring:
                    enc.stdin.write(raw)
                    next_emit_idx = frame_idx + 1
                    frame_idx += 1
                    continue

                bgr = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3)).copy()
                ring.append(_FrameSlot(index=frame_idx, t_sec=t_sec, bgr=bgr, active_job_indices=active,
                                       starts_clip=frame_idx in joins))

                while ring and (ring[-1].index - next_emit_idx) >= w_half:
                    target_slot = next((s for s in ring if s.index == next_emit_idx), None)
                    if target_slot is None:
                        break
                    _emit_slot(target_slot, enc.stdin)
                    next_emit_idx += 1
                    while ring and (next_emit_idx - ring[0].index) > w_half:
                        ring.popleft()
                    if ring:
                        _prune_caches(ring[0].index)

                frame_idx += 1

            while ring:
                target_slot = next((s for s in ring if s.index == next_emit_idx), None)
                if target_slot is None:
                    break
                _emit_slot(target_slot, enc.stdin)
                next_emit_idx += 1
                while ring and (next_emit_idx - ring[0].index) > w_half:
                    ring.popleft()
                if ring:
                    _prune_caches(ring[0].index)

            enc.stdin.close()
            dec.stdout.close()
            dec_rc = dec.wait(timeout=180)
            enc_rc = enc.wait(timeout=180)
            if dec_rc != 0 or enc_rc != 0:
                raise RuntimeError("视频无痕修补管线执行失败")
        except BaseException:
            for proc in (dec, enc):
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5)
                except (OSError, subprocess.SubprocessError):
                    pass
            raise
