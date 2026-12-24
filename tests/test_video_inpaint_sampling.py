"""智能补齐在已知底图上的结构、运动和切镜回归。"""

import cv2
import numpy as np

from desktop_runtime.video.inpaint import inpaint_frame_sequence


BOX = {"x": 55 / 360, "y": 78 / 240, "w": 250 / 360, "h": 77 / 240}
COVERED = np.s_[97:142, 66:295]


def _with_plate(image, dark=False):
    frame = image.copy()
    bg, fg = (0, 255) if dark else (255, 0)
    cv2.rectangle(frame, (66, 97), (294, 141), (bg,) * 3, -1)
    cv2.putText(frame, "SUBTITLE", (87, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (fg,) * 3, 3, cv2.LINE_AA)
    return frame


def test_inpaint_joins_diagonal_edges_and_only_replaces_plate():
    # 跑道斜穿白底。上下地面不同色，沿水平方向补齐才会保留边界。
    yy, xx = np.mgrid[:240, :360]
    blue = (242, 178, 76)
    ground = (206, 210, 214)
    base = np.where((yy > 93 + xx * 0.14)[..., None], ground, blue).astype(np.uint8)
    base[:75] = (56, 112, 35)
    for dark in [False, True]:
        burned = _with_plate(base, dark)
        restored = inpaint_frame_sequence([burned], [BOX])[0]
        assert cv2.absdiff(restored, base)[COVERED].mean() < 9
        assert np.array_equal(restored[:90], base[:90])
        assert np.array_equal(restored[151:], base[151:])
        assert np.array_equal(restored[:, :58], base[:, :58])


def test_inpaint_does_not_trim_wider_caption_inside_one_mask():
    clean = np.full((240, 360, 3), (241, 188, 94), np.uint8)
    narrow = clean.copy()
    cv2.rectangle(narrow, (122, 97), (238, 141), (255,) * 3, -1)
    cv2.putText(narrow, "ABC", (135, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0,) * 3, 3)
    frames = [narrow] * 5 + [_with_plate(clean)] + [narrow] * 5
    result = inpaint_frame_sequence(frames, [BOX])
    assert cv2.absdiff(result[5], clean)[COVERED].mean() < 2


def test_inpaint_foreground_crossing_plate_and_cut_guard():
    base = np.full((240, 360, 3), (249, 190, 84), np.uint8)
    base[:, 105:242] = (54, 47, 42)
    blue_scene = np.full_like(base, (195, 10, 10))
    burned = _with_plate(base)
    result = inpaint_frame_sequence(
        [blue_scene, burned, blue_scene], [{**BOX, "start_sec": 0.04, "end_sec": 0.08}],
    )
    assert cv2.absdiff(result[1], base)[COVERED].mean() < 5
    assert np.array_equal(result[0], blue_scene) and np.array_equal(result[2], blue_scene)


def test_inpaint_recovers_moving_texture_from_other_frames():
    rng = np.random.default_rng(2026)
    canvas = rng.integers(55, 196, (520, 410, 1), np.uint8).repeat(3, axis=2)
    canvas = cv2.GaussianBlur(canvas, (3, 3), 0.5)
    for i in range(100, 450, 19):
        cv2.line(canvas, (100, i), (300, i + 17), (16, 50, 75), 2)
    clean = [canvas[12 + i * 8:252 + i * 8, 15:375].copy() for i in range(31)]
    frames = [_with_plate(frame) for frame in clean]
    before = inpaint_frame_sequence([frames[15]], [BOX])[0]
    result = inpaint_frame_sequence(frames, [BOX])
    assert cv2.absdiff(before, clean[15])[COVERED].mean() > 20
    assert cv2.absdiff(result[15], clean[15])[COVERED].mean() < 2
    assert np.array_equal(frames[15], _with_plate(clean[15]))


def test_inpaint_uses_clear_background_at_subtitle_boundary():
    rng = np.random.default_rng(23)
    clean = rng.integers(55, 196, (240, 360, 3), np.uint8)
    frames = [clean.copy() for _ in range(11)]
    for index in range(3, 8):
        frames[index] = _with_plate(clean)
    result = inpaint_frame_sequence(frames, [{**BOX, "start_sec": 0.12, "end_sec": 0.32}])
    assert all(np.array_equal(frame[COVERED], clean[COVERED]) for frame in result)


def test_inpaint_never_borrows_across_deleted_segment():
    from erp_shared.video_edit import VideoCut

    background = np.full((240, 360, 3), (241, 188, 94), np.uint8)
    other = background.copy()
    other[105:130, 84:264] = (34, 32, 65)
    frames = [other.copy() for _ in range(4)] + [_with_plate(background) for _ in range(4)]
    cut = VideoCut(((0, 4), (12, 16)), 25)
    result = inpaint_frame_sequence(frames, [{**BOX, "start_sec": 0.16}], joins=cut.joins)
    assert np.array_equal(result[3], other)
    assert cv2.absdiff(result[4], background)[COVERED].mean() < 2


def test_spatial_ground_repair_preserves_texture_and_seams_without_donors():
    rng = np.random.default_rng(9)
    ground = rng.integers(100, 227, (240, 360, 3), np.uint8)
    ground = cv2.GaussianBlur(ground, (3, 3), 0.6)
    cv2.line(ground, (54, 0), (232, 239), (20, 20, 20), 3)
    scene = _with_plate(ground)
    result = inpaint_frame_sequence([scene], [BOX])[0]
    assert result[101:135, 191:270].std() > 10
    assert result[119, 140:148].min() < 65
