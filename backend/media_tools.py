import asyncio
import base64
import io
import math
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from google import genai

from backend import database as db
from backend.config import get_env_value
from backend.security import build_sanitized_subprocess_env
from backend.test_runner import (
    _assign_pid_to_job,
    _close_job_object,
    create_windows_job_object,
)
from backend.tools import (
    _effective_workspace,
    _get_file_lock,
    _infer_file_type,
    _resolve_safe_path,
    kill_process_tree,
)

try:
    import PIL
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    # Guard against decompression bombs on untrusted workspace images
    Image.MAX_IMAGE_PIXELS = 40_000_000
    _PILLOW_AVAILABLE = True
    _PILLOW_VERSION = getattr(PIL, "__version__", "")
except ImportError:  # pragma: no cover
    PIL = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    _PILLOW_AVAILABLE = False
    _PILLOW_VERSION = ""

_DEFAULT_IMAGE_MODEL = "gemini-nano-banana-2.1"
_DEFAULT_TTS_MODEL = "gemini-3.8-flash-tts"
_FFMPEG_INSTALL_HINT = "winget install Gyan.FFmpeg"

_SUPPORTED_IMAGE_ACTIONS = ["resize", "crop", "convert", "thumbnail", "watermark", "grid"]
_SUPPORTED_FFMPEG_OPS = ["trim", "compress", "extract_audio", "burn_subtitles", "slideshow"]

_GEN_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
_LOCAL_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_REF_IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_ALLOWED_ASPECT_RATIOS = {"1:1", "16:9", "9:16", "4:3", "3:4"}
_ALLOWED_WATERMARK_POSITIONS = {"bottom_right", "bottom_left", "top_left", "center"}
_ALLOWED_COMPRESS_PRESETS = {"ultrafast", "veryfast", "fast", "medium", "slow"}
_SUBTITLE_EXTENSIONS = {".srt", ".vtt"}
_AUDIO_EXTRACT_EXTENSIONS = {".mp3", ".wav"}

_MAX_PROMPT_CHARS = 4000
_MAX_REF_IMAGE_BYTES = 6 * 1024 * 1024
_MAX_GRID_PIXELS = 30_000_000
_UNSAFE_FILTER_CHARS = set(";'[],\n\r\x00")


def _atomic_write_file(
    target: Path,
    ws: Path,
    writer: Callable[[Path], None],
) -> os.stat_result:
    """Write a file atomically via mkstemp + os.replace inside the workspace file lock."""
    with _get_file_lock(target, ws):
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".crew_media_",
            suffix=target.suffix or ".tmp",
            dir=str(target.parent),
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            writer(tmp_path)
            for attempt in range(3):
                try:
                    os.replace(tmp_path, target)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return target.stat()


def _atomic_write_bytes(target: Path, data: bytes, ws: Path) -> os.stat_result:
    return _atomic_write_file(target, ws, lambda p: p.write_bytes(data))


def _save_pil_image(img: "Image.Image", target: Path, ws: Path, quality: int = 85) -> os.stat_result:
    ext = target.suffix.lower()
    fmt_map = {
        ".png": "PNG",
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".webp": "WEBP",
        ".bmp": "BMP",
    }
    fmt = fmt_map.get(ext)
    if not fmt:
        raise ValueError(f"Định dạng ảnh đích không hợp lệ: {ext}")

    save_img = img
    if fmt in ("JPEG", "BMP") and save_img.mode in ("RGBA", "LA", "P"):
        rgba = save_img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        save_img = bg
    elif fmt in ("JPEG", "BMP") and save_img.mode != "RGB":
        save_img = save_img.convert("RGB")

    save_kwargs: Dict[str, Any] = {}
    if fmt in ("JPEG", "WEBP"):
        save_kwargs["quality"] = quality

    return _atomic_write_file(target, ws, lambda p: save_img.save(p, format=fmt, **save_kwargs))


def _extract_media_data(interaction: Any, media_type: str) -> Optional[str]:
    """Extract base64 media payload from Interaction convenience property or steps."""
    attr = "output_image" if media_type == "image" else "output_audio"
    direct = getattr(interaction, attr, None)
    if direct is not None and getattr(direct, "data", None):
        return getattr(direct, "data")

    for step in getattr(interaction, "steps", None) or []:
        for item in getattr(step, "content", None) or []:
            if getattr(item, "type", None) == media_type and getattr(item, "data", None):
                return getattr(item, "data")
    return None


def _log_media_usage(model: str, interaction: Any) -> None:
    usage = getattr(interaction, "usage", None)
    if not usage:
        return
    try:
        tokens_in = int(getattr(usage, "total_input_tokens", 0) or 0)
        tokens_out = int(getattr(usage, "total_output_tokens", 0) or 0)
        db.log_usage(
            "media_engine",
            "gemini",
            model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=0.0,
            status="ok",
        )
    except Exception:
        pass


def _build_artifact(
    target: Path,
    ws: Path,
    stat: os.stat_result,
    summary: str,
    file_type_override: Optional[str] = None,
) -> Dict[str, Any]:
    rel = target.relative_to(ws).as_posix()
    return {
        "filename": target.name,
        "path": rel,
        "size_bytes": stat.st_size,
        "file_type": file_type_override or _infer_file_type(target.name),
        "updated_at": stat.st_mtime,
        "summary": summary,
    }


def _require_int(val: Any, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or isinstance(val, float) and not val.is_integer():
        if isinstance(val, str) and val.strip().lstrip("-").isdigit():
            return int(val.strip())
        raise ValueError(f"Tham số '{name}' phải là số nguyên hợp lệ.")
    return int(val)


def get_media_capabilities() -> Dict[str, Any]:
    """Inspect local and AI media capabilities without requiring optional dependencies to exist."""
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    return {
        "pillow_available": _PILLOW_AVAILABLE,
        "pillow_version": _PILLOW_VERSION,
        "gemini_media_configured": bool(get_env_value("GEMINI_API_KEY")),
        "image_model": _DEFAULT_IMAGE_MODEL,
        "tts_model": _DEFAULT_TTS_MODEL,
        "ffmpeg_available": bool(ffmpeg_path),
        "ffmpeg_path": ffmpeg_path or "",
        "ffprobe_available": bool(ffprobe_path),
        "ffmpeg_install_hint": _FFMPEG_INSTALL_HINT,
        "supported_image_actions": list(_SUPPORTED_IMAGE_ACTIONS),
        "supported_ffmpeg_ops": list(_SUPPORTED_FFMPEG_OPS),
    }


def _assert_online_for_cloud_media(feature_label: str) -> None:
    """Block cloud-only Gemini media APIs whenever 100% Offline Mode is active."""
    offline_mode = bool(db.get_all_settings().get("offline_mode", False))
    if offline_mode:
        raise RuntimeError(
            f"Chế độ 100% Offline đang bật: tính năng {feature_label} (Gemini Cloud) đã bị chặn để không gửi dữ liệu ra Internet."
        )


def generate_image(
    prompt: str,
    output_path: str = "assets/generated.png",
    aspect_ratio: str = "16:9",
    reference_image_path: str = "",
    model: str = _DEFAULT_IMAGE_MODEL,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generate or edit an image via Gemini Interactions API and save atomically into workspace."""
    _assert_online_for_cloud_media("tạo ảnh AI")
    prompt_text = (prompt or "").strip()
    if not prompt_text:
        raise ValueError("Prompt tạo ảnh không được để trống.")
    if len(prompt_text) > _MAX_PROMPT_CHARS:
        raise ValueError(f"Prompt tạo ảnh tối đa {_MAX_PROMPT_CHARS} ký tự.")

    ws = _effective_workspace(workspace_override)
    out_clean = (output_path or "").strip() or "assets/generated.png"
    if Path(out_clean).suffix.lower() not in _GEN_IMAGE_EXTENSIONS:
        out_clean = f"{out_clean}.png"
    target = _resolve_safe_path(out_clean, workspace_override=ws)

    api_key = get_env_value("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Chưa cấu hình GEMINI_API_KEY để tạo ảnh.")

    ref_clean = (reference_image_path or "").strip()
    if ref_clean:
        ref_path = _resolve_safe_path(ref_clean, workspace_override=ws)
        if not ref_path.exists() or not ref_path.is_file():
            raise FileNotFoundError(f"Không tìm thấy ảnh tham chiếu: {reference_image_path}")
        if ref_path.stat().st_size > _MAX_REF_IMAGE_BYTES:
            raise ValueError("Ảnh tham chiếu vượt quá giới hạn 6MB.")
        ref_mime = _REF_IMAGE_MIMES.get(ref_path.suffix.lower())
        if not ref_mime:
            raise ValueError("Định dạng ảnh tham chiếu không được hỗ trợ (png, jpg, jpeg, webp, gif).")
        b64_ref = base64.b64encode(ref_path.read_bytes()).decode("ascii")
        input_payload: Any = [
            {"type": "text", "text": prompt_text},
            {"type": "image", "data": b64_ref, "mime_type": ref_mime},
        ]
    else:
        input_payload = prompt_text

    ar = (aspect_ratio or "").strip()
    client = genai.Client(api_key=api_key)

    req_kwargs: Dict[str, Any] = {
        "model": model,
        "input": input_payload,
    }
    if ar in _ALLOWED_ASPECT_RATIOS:
        req_kwargs["response_format"] = {"type": "image", "aspect_ratio": ar}

    try:
        interaction = client.interactions.create(**req_kwargs)
    except Exception as exc:
        err_lower = str(exc).lower()
        is_param_rejection = isinstance(exc, TypeError) or any(
            k in err_lower for k in ("response_format", "aspect_ratio", "image_config", "unknown field")
        )
        if "response_format" not in req_kwargs or not is_param_rejection:
            raise
        fallback_input = (
            f"{prompt_text} (aspect ratio {ar})"
            if not ref_clean and ar in _ALLOWED_ASPECT_RATIOS
            else input_payload
        )
        interaction = client.interactions.create(model=model, input=fallback_input)

    b64_img = _extract_media_data(interaction, "image")
    if not b64_img:
        raise RuntimeError("Model không trả về dữ liệu ảnh.")

    img_bytes = base64.b64decode(b64_img)
    if target.suffix.lower() in {".jpg", ".jpeg", ".webp"}:
        if not _PILLOW_AVAILABLE:
            raise RuntimeError("Cần cài đặt Pillow để chuyển đổi ảnh sang JPG/WEBP.")
        with Image.open(io.BytesIO(img_bytes)) as im:
            im.load()
            stat = _save_pil_image(im, target, ws, quality=90)
    else:
        stat = _atomic_write_bytes(target, img_bytes, ws)

    _log_media_usage(model, interaction)
    return {
        "ok": True,
        "model": model,
        "artifact": _build_artifact(target, ws, stat, f"Ảnh tạo từ AI ({model})"),
    }


def _load_pil_image_locked(path: Path, ws: Path) -> "Image.Image":
    with _get_file_lock(path, ws):
        with Image.open(path) as im:
            im.load()
            transposed = ImageOps.exif_transpose(im)
            return transposed.copy()


def _apply_resize(img: "Image.Image", opts: Dict[str, Any]) -> "Image.Image":
    raw_w = opts.get("width")
    raw_h = opts.get("height")
    if raw_w is None and raw_h is None:
        raise ValueError("Hành động resize cần ít nhất 'width' hoặc 'height'.")

    target_w = _require_int(raw_w, "width") if raw_w is not None else None
    target_h = _require_int(raw_h, "height") if raw_h is not None else None
    if target_w is not None and not (1 <= target_w <= 4096):
        raise ValueError("width phải nằm trong khoảng 1..4096.")
    if target_h is not None and not (1 <= target_h <= 4096):
        raise ValueError("height phải nằm trong khoảng 1..4096.")

    keep_aspect = bool(opts.get("keep_aspect", True))
    orig_w, orig_h = img.size

    if target_w is not None and target_h is not None:
        if keep_aspect:
            scale = min(target_w / orig_w, target_h / orig_h)
            new_w = max(1, min(4096, round(orig_w * scale)))
            new_h = max(1, min(4096, round(orig_h * scale)))
        else:
            new_w, new_h = target_w, target_h
    elif target_w is not None:
        new_w = target_w
        new_h = max(1, min(4096, round(orig_h * (new_w / orig_w))))
    else:
        assert target_h is not None
        new_h = target_h
        new_w = max(1, min(4096, round(orig_w * (new_h / orig_h))))

    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _apply_crop(img: "Image.Image", opts: Dict[str, Any]) -> "Image.Image":
    for key in ("left", "top", "right", "bottom"):
        if key not in opts:
            raise ValueError(f"Hành động crop thiếu tham số '{key}'.")
    left = _require_int(opts["left"], "left")
    top = _require_int(opts["top"], "top")
    right = _require_int(opts["right"], "right")
    bottom = _require_int(opts["bottom"], "bottom")

    if not (0 <= left < right <= img.width):
        raise ValueError(f"Tọa độ ngang không hợp lệ: left={left}, right={right}, width={img.width}.")
    if not (0 <= top < bottom <= img.height):
        raise ValueError(f"Tọa độ dọc không hợp lệ: top={top}, bottom={bottom}, height={img.height}.")
    return img.crop((left, top, right, bottom))


def _apply_watermark(img: "Image.Image", opts: Dict[str, Any]) -> "Image.Image":
    text = str(opts.get("text", "") or "").strip()
    if not text:
        raise ValueError("Watermark text không được để trống.")
    if len(text) > 120:
        raise ValueError("Watermark text tối đa 120 ký tự.")

    position = str(opts.get("position", "bottom_right") or "bottom_right").strip()
    if position not in _ALLOWED_WATERMARK_POSITIONS:
        raise ValueError(f"Vị trí watermark không hợp lệ: {position}")

    work = img.convert("RGBA")
    overlay = Image.new("RGBA", work.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    font_size = max(14, min(48, work.width // 28))
    try:
        font = ImageFont.load_default(size=font_size)
    except TypeError:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = max(1, bbox[2] - bbox[0])
    text_h = max(1, bbox[3] - bbox[1])

    pad_box = max(6, font_size // 3)
    margin = max(12, min(work.width, work.height) // 30)
    box_w = text_w + pad_box * 2
    box_h = text_h + pad_box * 2

    if position == "bottom_right":
        bx = max(0, work.width - box_w - margin)
        by = max(0, work.height - box_h - margin)
    elif position == "bottom_left":
        bx = margin
        by = max(0, work.height - box_h - margin)
    elif position == "top_left":
        bx = margin
        by = margin
    else:  # center
        bx = max(0, (work.width - box_w) // 2)
        by = max(0, (work.height - box_h) // 2)

    draw.rectangle([bx, by, bx + box_w, by + box_h], fill=(0, 0, 0, 150))
    draw.text(
        (bx + pad_box - bbox[0], by + pad_box - bbox[1]),
        text,
        font=font,
        fill=(255, 255, 255, 235),
    )
    return Image.alpha_composite(work, overlay)


def _apply_grid(
    first_img: "Image.Image",
    opts: Dict[str, Any],
    ws: Path,
) -> "Image.Image":
    extra_raw = opts.get("extra_inputs") or []
    if not isinstance(extra_raw, list):
        raise ValueError("'extra_inputs' phải là danh sách đường dẫn ảnh.")
    if len(extra_raw) > 8:
        raise ValueError("Lưới ảnh chỉ hỗ trợ tối đa 8 ảnh phụ (tổng 9 ảnh).")

    images: List[Image.Image] = [first_img]
    for rel_extra in extra_raw:
        if not isinstance(rel_extra, str) or not rel_extra.strip():
            raise ValueError("Mỗi phần tử trong 'extra_inputs' phải là đường dẫn chuỗi hợp lệ.")
        extra_path = _resolve_safe_path(rel_extra, workspace_override=ws)
        if not extra_path.exists() or not extra_path.is_file():
            raise FileNotFoundError(f"Không tìm thấy ảnh phụ cho grid: {rel_extra}")
        images.append(_load_pil_image_locked(extra_path, ws))

    cols = _require_int(opts.get("cols", 2), "cols")
    if not (1 <= cols <= 9):
        raise ValueError("Số cột 'cols' phải nằm trong khoảng 1..9.")
    cols = min(cols, len(images))

    rows = math.ceil(len(images) / cols)
    cell_w = min(1024, max(64, first_img.width))
    cell_h = min(1024, max(64, first_img.height))

    total_pixels = cols * cell_w * rows * cell_h
    if total_pixels > _MAX_GRID_PIXELS:
        scale = math.sqrt(_MAX_GRID_PIXELS / total_pixels)
        cell_w = max(64, int(cell_w * scale))
        cell_h = max(64, int(cell_h * scale))

    canvas = Image.new("RGBA", (cols * cell_w, rows * cell_h), (24, 24, 28, 255))
    for idx, im in enumerate(images):
        r, c = divmod(idx, cols)
        tile = ImageOps.fit(im.convert("RGBA"), (cell_w, cell_h), Image.Resampling.LANCZOS)
        canvas.paste(tile, (c * cell_w, r * cell_h))
    return canvas


def transform_image(
    input_path: str,
    output_path: str,
    action: str,
    params: Optional[Dict[str, Any]] = None,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Process an image locally using Pillow (no API key required) and save atomically."""
    if not _PILLOW_AVAILABLE:
        raise RuntimeError("Chưa cài đặt Pillow để xử lý ảnh cục bộ.")

    if action not in _SUPPORTED_IMAGE_ACTIONS:
        raise ValueError(f"Action '{action}' không hợp lệ. Hỗ trợ: {', '.join(_SUPPORTED_IMAGE_ACTIONS)}")

    ws = _effective_workspace(workspace_override)
    src = _resolve_safe_path(input_path, workspace_override=ws)
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"Không tìm thấy ảnh nguồn: {input_path}")

    dst = _resolve_safe_path(output_path, workspace_override=ws)
    if dst.suffix.lower() not in _LOCAL_IMAGE_EXTENSIONS:
        raise ValueError("Định dạng ảnh đích phải thuộc: .png, .jpg, .jpeg, .webp, .bmp.")

    opts = dict(params or {})
    base_img = _load_pil_image_locked(src, ws)
    quality = 85

    if action == "resize":
        out_img = _apply_resize(base_img, opts)
    elif action == "crop":
        out_img = _apply_crop(base_img, opts)
    elif action == "thumbnail":
        max_size = _require_int(opts.get("max_size", 512), "max_size")
        if not (32 <= max_size <= 4096):
            raise ValueError("max_size phải nằm trong khoảng 32..4096.")
        out_img = base_img.copy()
        out_img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    elif action == "convert":
        quality = _require_int(opts.get("quality", 85), "quality")
        if not (1 <= quality <= 95):
            raise ValueError("quality phải nằm trong khoảng 1..95.")
        out_img = base_img.copy()
    elif action == "watermark":
        out_img = _apply_watermark(base_img, opts)
    else:  # grid
        out_img = _apply_grid(base_img, opts, ws)

    stat = _save_pil_image(out_img, dst, ws, quality=quality)
    return {
        "ok": True,
        "action": action,
        "dimensions": [out_img.width, out_img.height],
        "artifact": _build_artifact(
            dst,
            ws,
            stat,
            f"Xử lý ảnh ({action}) {out_img.width}x{out_img.height}",
        ),
    }


def generate_speech_tts(
    text: str,
    output_path: str = "assets/voiceover.wav",
    voice: str = "Kore",
    style: str = "clear, natural narration",
    model: str = _DEFAULT_TTS_MODEL,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Synthesize speech audio via Gemini 3.8 TTS Interactions API and save WAV atomically."""
    _assert_online_for_cloud_media("tạo giọng đọc TTS")
    text_clean = (text or "").strip()
    if not text_clean:
        raise ValueError("Nội dung văn bản đọc TTS không được để trống.")
    if len(text_clean) > _MAX_PROMPT_CHARS:
        raise ValueError(f"Nội dung văn bản đọc TTS tối đa {_MAX_PROMPT_CHARS} ký tự.")

    ws = _effective_workspace(workspace_override)
    out_clean = (output_path or "").strip() or "assets/voiceover.wav"
    if Path(out_clean).suffix.lower() != ".wav":
        out_clean = f"{out_clean}.wav"
    target = _resolve_safe_path(out_clean, workspace_override=ws)

    api_key = get_env_value("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Chưa cấu hình GEMINI_API_KEY để tạo giọng đọc TTS.")

    style_clean = (style or "").strip()
    voice_clean = (voice or "").strip() or "Kore"

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    interaction = client.interactions.create(
        model=model,
        input=[{
            "type": "user_input",
            "content": [{
                "type": "text",
                "text": text_clean,
                "annotations": [{"type": "speech_metadata", "style": style_clean}] if style_clean else [],
            }],
        }],
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": voice_clean}]},
    )

    b64_audio = _extract_media_data(interaction, "audio")
    if not b64_audio:
        raise RuntimeError("Model TTS không trả về dữ liệu âm thanh.")

    audio_bytes = base64.b64decode(b64_audio)
    stat = _atomic_write_bytes(target, audio_bytes, ws)
    _log_media_usage(model, interaction)

    return {
        "ok": True,
        "model": model,
        "voice": voice_clean,
        "artifact": _build_artifact(
            target,
            ws,
            stat,
            f"Giọng đọc TTS ({voice_clean})",
            file_type_override="WAV Audio",
        ),
    }


def _validate_no_unsafe_filter_chars(raw_path: str, label: str) -> None:
    if any(ch in _UNSAFE_FILTER_CHARS for ch in raw_path):
        raise ValueError(f"{label} chứa ký tự không an toàn cho filter ffmpeg.")


def _write_concat_list_file(
    concat_path: Path,
    image_paths: List[Path],
    seconds_per_slide: float,
) -> None:
    lines: List[str] = []
    for img_p in image_paths:
        p_str = img_p.as_posix()
        if any(ch in p_str for ch in ("'", "\n", "\r", "\x00")):
            raise ValueError(f"Đường dẫn ảnh slideshow chứa ký tự không hợp lệ: {img_p.name}")
        lines.append(f"file '{p_str}'")
        lines.append(f"duration {seconds_per_slide:.3f}")
    # Repeat final frame per ffmpeg concat demuxer requirement so last slide holds full duration
    last_str = image_paths[-1].as_posix()
    lines.append(f"file '{last_str}'")
    concat_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_ffmpeg_argv(
    ffmpeg_bin: str,
    operation: str,
    resolved_inputs: List[Path],
    resolved_output: Path,
    options: Dict[str, Any],
) -> List[str]:
    """Build and strictly validate an argv list for ffmpeg without shell interpolation."""
    if operation not in _SUPPORTED_FFMPEG_OPS:
        raise ValueError(f"Operation '{operation}' không hợp lệ. Hỗ trợ: {', '.join(_SUPPORTED_FFMPEG_OPS)}")

    opts = dict(options or {})

    if operation == "trim":
        if len(resolved_inputs) != 1:
            raise ValueError("Operation 'trim' yêu cầu đúng 1 file đầu vào.")
        start_val = opts.get("start_sec", 0.0)
        dur_val = opts.get("duration_sec")
        if dur_val is None:
            raise ValueError("Operation 'trim' yêu cầu tham số 'duration_sec'.")
        if isinstance(start_val, bool) or isinstance(dur_val, bool):
            raise ValueError("start_sec/duration_sec phải là số hợp lệ.")
        start_sec = float(start_val)
        duration_sec = float(dur_val)
        if not math.isfinite(start_sec) or start_sec < 0:
            raise ValueError("start_sec phải >= 0.")
        if not math.isfinite(duration_sec) or not (0 < duration_sec <= 3600):
            raise ValueError("duration_sec phải > 0 và <= 3600 giây.")
        return [
            ffmpeg_bin,
            "-y",
            "-ss",
            f"{start_sec:.3f}",
            "-i",
            str(resolved_inputs[0]),
            "-t",
            f"{duration_sec:.3f}",
            "-c",
            "copy",
            str(resolved_output),
        ]

    if operation == "compress":
        if len(resolved_inputs) != 1:
            raise ValueError("Operation 'compress' yêu cầu đúng 1 file đầu vào.")
        crf = _require_int(opts.get("crf", 26), "crf")
        if not (18 <= crf <= 35):
            raise ValueError("crf phải nằm trong khoảng 18..35.")
        preset = str(opts.get("preset", "medium") or "medium").strip()
        if preset not in _ALLOWED_COMPRESS_PRESETS:
            raise ValueError(f"preset phải thuộc: {', '.join(sorted(_ALLOWED_COMPRESS_PRESETS))}.")
        argv = [
            ffmpeg_bin,
            "-y",
            "-i",
            str(resolved_inputs[0]),
            "-c:v",
            "libx264",
            "-crf",
            str(crf),
            "-preset",
            preset,
        ]
        if opts.get("max_width") is not None:
            max_width = _require_int(opts["max_width"], "max_width")
            if not (240 <= max_width <= 3840) or max_width % 2 != 0:
                raise ValueError("max_width phải là số chẵn trong khoảng 240..3840.")
            argv.extend(["-vf", f"scale='min({max_width},iw)':-2"])
        argv.extend(["-c:a", "aac", "-movflags", "+faststart", str(resolved_output)])
        return argv

    if operation == "extract_audio":
        if len(resolved_inputs) != 1:
            raise ValueError("Operation 'extract_audio' yêu cầu đúng 1 file đầu vào.")
        out_ext = resolved_output.suffix.lower()
        if out_ext not in _AUDIO_EXTRACT_EXTENSIONS:
            raise ValueError("Operation 'extract_audio' chỉ hỗ trợ xuất ra .mp3 hoặc .wav.")
        if out_ext == ".mp3":
            return [
                ffmpeg_bin,
                "-y",
                "-i",
                str(resolved_inputs[0]),
                "-vn",
                "-c:a",
                "libmp3lame",
                "-q:a",
                "2",
                str(resolved_output),
            ]
        return [
            ffmpeg_bin,
            "-y",
            "-i",
            str(resolved_inputs[0]),
            "-vn",
            "-c:a",
            "pcm_s16le",
            str(resolved_output),
        ]

    if operation == "burn_subtitles":
        if len(resolved_inputs) != 2:
            raise ValueError("Operation 'burn_subtitles' yêu cầu đúng 2 file: [video_path, srt_path].")
        video_path, srt_path = resolved_inputs
        if srt_path.suffix.lower() not in _SUBTITLE_EXTENSIONS:
            raise ValueError("File phụ đề thứ 2 phải có đuôi .srt hoặc .vtt.")

        cwd_root = opts.get("_cwd")
        if isinstance(cwd_root, Path) and srt_path.is_relative_to(cwd_root):
            sub_str = srt_path.relative_to(cwd_root).as_posix()
        else:
            sub_str = srt_path.as_posix()

        _validate_no_unsafe_filter_chars(sub_str, "Đường dẫn phụ đề")
        if ":" in sub_str:
            sub_str = sub_str.replace(":", "\\:")

        return [
            ffmpeg_bin,
            "-y",
            "-i",
            str(video_path),
            "-vf",
            f"subtitles={sub_str}",
            "-c:a",
            "copy",
            str(resolved_output),
        ]

    # slideshow
    if not resolved_inputs:
        raise ValueError("Operation 'slideshow' yêu cầu ít nhất 1 ảnh đầu vào.")

    audio_input: Optional[Path] = None
    image_inputs = list(resolved_inputs)
    if len(image_inputs) >= 2 and image_inputs[-1].suffix.lower() in _AUDIO_EXTRACT_EXTENSIONS:
        audio_input = image_inputs.pop()

    for img_p in image_inputs:
        if img_p.suffix.lower() not in _LOCAL_IMAGE_EXTENSIONS:
            raise ValueError(f"File ảnh slideshow không hợp lệ: {img_p.name}")

    sec_raw = opts.get("seconds_per_slide", 3)
    if isinstance(sec_raw, bool):
        raise ValueError("seconds_per_slide phải là số hợp lệ.")
    seconds_per_slide = float(sec_raw)
    if not math.isfinite(seconds_per_slide) or not (1 <= seconds_per_slide <= 60):
        raise ValueError("seconds_per_slide phải nằm trong khoảng 1..60 giây.")

    concat_opt = opts.get("_concat_list_path")
    if isinstance(concat_opt, Path):
        concat_path = concat_opt
    else:
        fd, tmp_concat = tempfile.mkstemp(prefix="crew_slideshow_", suffix=".txt")
        os.close(fd)
        concat_path = Path(tmp_concat)

    _write_concat_list_file(concat_path, image_inputs, seconds_per_slide)

    argv = [
        ffmpeg_bin,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_path),
    ]
    if audio_input is not None:
        argv.extend(["-i", str(audio_input), "-c:a", "aac", "-shortest"])
    argv.extend([
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-vf",
        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        str(resolved_output),
    ])
    return argv


async def process_media_ffmpeg(
    operation: str,
    input_files: List[str],
    output_path: str,
    options: Optional[Dict[str, Any]] = None,
    timeout: float = 120.0,
    workspace_override: Optional[Path] = None,
    progress_cb: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Run validated ffmpeg media operations in a sanitized subprocess with Windows Job Object guard."""
    if operation not in _SUPPORTED_FFMPEG_OPS:
        raise ValueError(f"Operation '{operation}' không hợp lệ. Hỗ trợ: {', '.join(_SUPPORTED_FFMPEG_OPS)}")
    if not isinstance(input_files, list) or not input_files:
        raise ValueError("Cần cung cấp danh sách file đầu vào.")

    ws = _effective_workspace(workspace_override)
    resolved_inputs = [_resolve_safe_path(p, workspace_override=ws) for p in input_files]
    resolved_output = _resolve_safe_path(output_path, workspace_override=ws)

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return {
            "ok": False,
            "ffmpeg_missing": True,
            "error": f"Chưa cài đặt ffmpeg trên máy. Cài nhanh bằng lệnh: {_FFMPEG_INSTALL_HINT}",
            "install_hint": _FFMPEG_INSTALL_HINT,
        }

    for src in resolved_inputs:
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"Không tìm thấy file đầu vào: {src.relative_to(ws).as_posix()}")

    run_timeout = min(max(float(timeout), 1.0), 600.0)
    resolved_output.parent.mkdir(parents=True, exist_ok=True)

    opts = dict(options or {})
    opts["_cwd"] = ws

    temp_dir = tempfile.TemporaryDirectory(prefix="crew_ffmpeg_")
    temp_dir_path = Path(temp_dir.name)
    if operation == "slideshow":
        opts["_concat_list_path"] = temp_dir_path / "concat.txt"

    fd, tmp_out_name = tempfile.mkstemp(
        prefix=".crew_ffmpeg_",
        suffix=resolved_output.suffix or ".tmp",
        dir=str(resolved_output.parent),
    )
    os.close(fd)
    tmp_out_path = Path(tmp_out_name)

    job_handle = create_windows_job_object()
    proc: Optional[asyncio.subprocess.Process] = None

    try:
        argv = build_ffmpeg_argv(ffmpeg_bin, operation, resolved_inputs, tmp_out_path, opts)

        if progress_cb:
            cb_res = progress_cb(f"Đang xử lý media ({operation})...")
            if asyncio.iscoroutine(cb_res) or hasattr(cb_res, "__await__"):
                await cb_res

        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(ws),
            env=build_sanitized_subprocess_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _assign_pid_to_job(job_handle, proc.pid)

        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=run_timeout)
        except asyncio.TimeoutError:
            _close_job_object(job_handle)
            job_handle = None
            await kill_process_tree(proc)
            return {
                "ok": False,
                "ffmpeg_missing": False,
                "error": f"ffmpeg vượt quá thời gian ({run_timeout:.0f}s) và đã tự dừng.",
            }
        except asyncio.CancelledError:
            _close_job_object(job_handle)
            job_handle = None
            await kill_process_tree(proc)
            raise

        if proc.returncode != 0:
            err_msg = stderr_b.decode("utf-8", errors="replace").strip()
            return {
                "ok": False,
                "ffmpeg_missing": False,
                "exit_code": int(proc.returncode or 1),
                "error": err_msg[-1500:] or f"ffmpeg thất bại với mã thoát {proc.returncode}.",
            }

        with _get_file_lock(resolved_output, ws):
            for attempt in range(3):
                try:
                    os.replace(tmp_out_path, resolved_output)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05)
            stat = resolved_output.stat()

        return {
            "ok": True,
            "operation": operation,
            "artifact": _build_artifact(
                resolved_output,
                ws,
                stat,
                f"Xử lý media ({operation})",
            ),
        }
    finally:
        _close_job_object(job_handle)
        try:
            tmp_out_path.unlink(missing_ok=True)
        except OSError:
            pass
        temp_dir.cleanup()
