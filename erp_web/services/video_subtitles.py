"""字幕轨、校对与翻译的编排。原始轨道只读，自动去字不依赖模型。"""
from __future__ import annotations

import re

from erp_shared.video_contracts import OCR_VERSION, OcrTrack, fingerprint
from erp_web.stores.video_job_store import next_step
from .video_inputs import normalized_options


def ocr_key(job):
    return fingerprint([OCR_VERSION, job["source_id"], job.get("roi")])


def scan_options(job):
    info = job["timeline"]
    return {"fps": info["fps"], "duration": info["duration"], "roi": job.get("roi")}


def trusted_segments(job):
    track = job.get("ocr", {})
    return [track["segments"][i] for i in track.get("trusted", [])]


def _check_translation(text: str, language: str) -> bool:
    if not text or len(text) > 200 or re.search(r"[\x00-\x08\x0b-\x1f]", text):
        return False
    key = language.lower().split("-")[0]
    for names, pattern in (
        ({"ru", "俄文", "俄语", "russian", "русский"}, r"[А-Яа-яЁё]"),
        ({"ko", "韩语", "韩文", "korean"}, r"[가-힣]"),
        ({"ja", "日语", "日文", "japanese"}, r"[\u3040-\u30ff]"),
        ({"ar", "阿拉伯语", "arabic"}, r"[\u0600-\u06ff]"),
        ({"th", "泰语", "thai"}, r"[\u0e00-\u0e7f]"),
    ):
        if key in names:
            return bool(re.search(pattern, text) and (key in {"ja", "日语", "日文", "japanese"}
                                                     or not re.search(r"[\u3400-\u9fff]", text)))
    return bool(re.search("[A-Za-zÀ-ÿ]", text) and not re.search(r"[\u3400-\u9fffА-Яа-яЁё]", text))


def translation_version(ctx):
    config = ctx.config.load_app_config()
    bindings = config.get("ai_use_case_bindings") or {}
    binding = bindings.get("text.translate") or bindings.get("global.chat") or {}
    models = [model for model in config.get("ai_models", []) if model.get("id") == binding.get("model_id")]
    return fingerprint(["video-subtitle-v1", binding, models])


def _translations(ctx, store, job, rows, translate):
    language = job["target_language"]
    version = translation_version(ctx)
    if job.get("translation_version", version) != version:
        raise ValueError("译文模型配置发生变化，请重新确认翻译目标")
    job["translation_version"] = version
    originals = {str(i): row["sourceText"] for i, row in enumerate(rows)}
    key = fingerprint([originals, language, version])
    cached = store.cached("translations", key)
    if cached is not None:
        translations = cached
        job["translation_cached"] = True
    elif translate is None:
        return None
    else:
        payload, code = translate({"content": originals, "domain": "video-" + version[:20],
                                   "target_language": language, "bypass_cache": True})
        if code != 200 or not payload.get("ok"):
            raise ValueError("翻译服务未完成")
        translations = payload.get("translations") or {}
    if set(originals) != set(translations) or not all(
        isinstance(value, str) and _check_translation(value.strip(), language) for value in translations.values()
    ):
        raise ValueError("译文缺句、过长或目标语言不符")
    if cached is None:
        store.remember("translations", key, translations)
    return [translations[k].strip() for k in originals]


def apply_track(ctx, store, job, raw, translate):
    track = OcrTrack.model_validate(raw)
    if any(s.endSec > job["timeline"]["duration"] + 0.05 for s in track.segments):
        raise ValueError("字幕时段超出原片")
    if track.status == "ready" and any(
        track.segments[i].w * track.segments[i].h > 0.22 or track.segments[i].h > 0.27
        or track.segments[i].confidence < 0.72 for i in track.trusted
    ):
        raise ValueError("自动遮罩或字幕置信度不符合要求")
    job.update(ocr=track.model_dump(), recognized_count=track.count)
    if track.status != "overflow" and not job.get("ocr_cached") and job["status"] != "translating":
        store.remember("ocr", ocr_key(job), job["ocr"])
    if track.status == "no_subtitles":
        job.update(status="no_subtitles", reason="未识别到中文字幕，已保留原片，未换配乐或采用")
        return
    if track.status != "ready":
        job.update(status="review", review_points=job["ocr"]["issues"], reason=track.issues[0].reason)
        return
    if job["preset"] == "scan":
        job.update(status="completed")
        return
    rows = trusted_segments(job)
    if job["preset"] == "translate":
        try:
            job["translations"] = _translations(ctx, store, job, rows, translate)
            if job["translations"] is None:
                job.pop("translations")
                job.update(status="translating", progress=0)
                return
        except Exception as exc:
            # 供应商错误可能含请求详情。只返回本地校验原因，并保留可供校对的完整原文。
            reason = str(exc) if type(exc) is ValueError and str(exc).startswith("译文") else "翻译服务未完成，请核对模型配置后重试"
            job.update(status="review", reason=reason, review_points=[{"time": rows[0]["startSec"], "reason": reason}])
            return
    masks, subtitles = [], []
    style = job.get("erase_mode", "inpaint")
    for i, row in enumerate(rows):
        region = {k: row[k] for k in ("x", "y", "w", "h")}
        region.update(start_sec=row["startSec"], end_sec=row["endSec"])
        if job["preset"] == "translate":
            if style == "none":
                # 保留原字时另在上方排版，避免中外文相互覆盖。
                region.update(x=0.04, w=0.92, y=max(0.02, row["y"] - 0.17), h=0.16)
            subtitles.append(dict(region, text=job["translations"][i], erase_mode=style, bg_style="bar"))
        else:
            masks.append(dict(region, style=style, opacity=1.0))
    job["options"] = normalized_options({**job["options"], "masks": masks, "subtitles": subtitles},
                                        timeline=job["timeline"])
    job.update(processed_count=len(rows), verify_original=style != "none")
    next_step(job, "render")


def request_scan(ctx, store, job, translate):
    cached = store.cached("ocr", ocr_key(job))
    if cached is None:
        next_step(job, "ocr")
        return
    job["ocr_cached"] = True
    apply_track(ctx, store, job, cached, translate)
