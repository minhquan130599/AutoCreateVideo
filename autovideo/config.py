from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
EXTENSIONS_ROOT = APP_ROOT.parent
MUSE_API_ROOT = EXTENSIONS_ROOT / "MuseAI-API"

# Reuse the Muse client library from the sibling MuseAI-API project.
if str(MUSE_API_ROOT) not in sys.path:
    sys.path.insert(0, str(MUSE_API_ROOT))

SETTINGS_PATH = APP_ROOT / "settings.json"
RUNS_DIR = APP_ROOT / "runs"  # older file-based task history (imported into autovideo.db once)
OUTPUT_DIR = APP_ROOT / "output"

DEFAULT_CONTINUE_MESSAGE = (
    "Làm tiếp ngay các ảnh còn thiếu: {missing_list} (đã có {have}/{target} ảnh). "
    "Giữ nguyên bối cảnh, sản phẩm, nhãn và phong cách như các ảnh trước, đặt nhãn ảnh đúng số thứ tự. "
    "Không cần hỏi lại, không cần gửi lại ảnh đã làm."
)
# Prompts are sent exactly as VideoScript wrote them; prefixes are optional.
DEFAULT_IMAGE_PREFIX = ""
DEFAULT_VIDEO_PREFIX = ""
DEFAULT_VIDEO_RETRY_MESSAGE = (
    "Tiếp. Làm nốt các cảnh còn thiếu hoặc lỗi, rồi ghép tất cả thành 1 video hoàn chỉnh duy nhất "
    "dài {duration} giây theo đúng mô tả trên và gửi file video cuối cùng. Không cần hỏi lại."
)

# Optional text appended after VideoScript's prompts (off unless filled in).
RECOMMENDED_IMAGE_SUFFIX = (
    "Giữ nguyên 100% sản phẩm trong ảnh tham chiếu đính kèm: đúng bao bì, hình dạng, màu sắc, "
    "kích thước, chất liệu và chữ trên nhãn (nếu có). Không đổi sang sản phẩm khác, không tự thêm "
    "nhãn, logo hay chữ. Nếu prompt mô tả sản phẩm khác với ảnh tham chiếu thì làm theo ảnh tham chiếu."
)
# The clip plan / stitching now comes from VideoScript's Muse prompt; this only
# reinforces product fidelity.
RECOMMENDED_VIDEO_SUFFIX = (
    "Giữ nguyên 100% sản phẩm như trong các ảnh đính kèm: cùng bao bì, hình dạng, màu sắc, chất liệu; "
    "không thay bằng sản phẩm khác, không thêm nhãn, logo hay chữ."
)

DEFAULTS: dict[str, Any] = {
    # Sources
    "products_dir": str(APP_ROOT / "products"),
    "muse_accounts_dir": str(MUSE_API_ROOT / ".muse-web" / "accounts"),
    "videoscript_url": "http://127.0.0.1:47730",
    # VideoScript script generation (/api/generate-job body)
    "vs_api_key": "",
    "vs_model": "gpt-6-luna",
    "vs_base_url": "https://opencode.ai/zen/go/v1",
    "vs_protocol": "auto",
    "vs_max_tokens": 32000,
    "vs_background_option": "auto",
    "vs_bright_only": False,  # only bright, fresh daylight settings
    "vs_custom_background": "",
    "vs_video_duration": 15,
    "vs_muse_clip_seconds": 10,
    "vs_muse_mode": "block",
    # How the scene frames are made before the video:
    #   product           no images, the video comes straight from the product photos
    #   scenes            Muse draws each scene image (several turns)
    #   storyboard        Muse draws ONE storyboard image with every scene, cut into panels
    #   storyboard_manual you make the storyboard (e.g. in ChatGPT) from the copied prompt and upload it
    "image_mode": "scenes",
    "skip_images": False,  # = image_mode "product" (kept for older settings / VideoScript)
    "vs_num_scenes": 5,
    "vs_num_videos": 1,
    "vs_aspect_ratio": "9:16",
    "vs_additional_prompt": "",
    "vs_prompt_language": "vi",
    "vs_packaging_enabled": False,
    "vs_packaging_shape": "random",
    "vs_max_product_images": 4,
    "vs_timeout": 900,
    # Concurrency: threads = Muse workers of one task; account_max_chats = chats
    # one Muse account runs at once over every task (shared by all users).
    "threads": 2,
    "account_max_chats": 2,
    "script_concurrency": 2,
    "muse_retries": 3,
    # Muse image stage
    "muse_max_input_images": 4,
    "image_prefix": DEFAULT_IMAGE_PREFIX,
    "image_suffix": "",
    "continue_message": DEFAULT_CONTINUE_MESSAGE,
    "max_image_rounds": 5,
    "image_round_timeout": 600,
    "image_idle_seconds": 20,
    # Muse video stage
    "video_prefix": DEFAULT_VIDEO_PREFIX,
    "video_suffix": "",
    "video_retry_message": DEFAULT_VIDEO_RETRY_MESSAGE,
    "video_timeout": 1800,
    "video_idle_seconds": 90,
    "video_attempts": 3,
    # Video engine: "muse" (chat with Muse) or "dola" (dola-render-gateway, Seedance).
    # Images are always made with Muse.
    "video_engine": "muse",
    "dola_url": "http://127.0.0.1:47700",
    "dola_api_key": "",
    "dola_model": "seedance-2.0",
    "dola_duration": 0,          # 0 = shortest Dola length (10/15/30s) that fits the script
    "dola_timeout": 2400,
    "dola_max_images": 6,
    # Voice-over: VideoScript writes the spoken lines, a VieNeu TTS server reads them over the
    # finished video (its own sound muted, or kept quieter).
    "voice_enabled": False,
    "voice_url": "http://192.168.110.113:8002",
    "voice_id": "",
    "voice_style": "review",
    "voice_style_custom": "",
    "voice_temperature": 80,     # x100 (0.8)
    "voice_speed": 100,          # % of the voice's own pace
    "voice_volume": 100,         # %
    "voice_original_volume": 0,  # % of the video's own sound kept under the voice (0 = muted)
}

# Shared by every user (one machine, one set of accounts and services); everything else
# is kept per user so people do not change each other's settings.
SYSTEM_KEYS = {"products_dir", "muse_accounts_dir", "account_max_chats", "videoscript_url",
               "dola_url", "dola_api_key", "voice_url"}
SECRET_KEYS = ("vs_api_key", "dola_api_key")


def looks_like_key(value: object) -> bool:
    """An API key is a long token without spaces (a password autofilled by the browser is not)."""
    text = str(value or "")
    return len(text) >= 20 and not any(ch.isspace() for ch in text)
DOLA_DURATIONS = (10, 15, 30)
IMAGE_MODES = ("product", "scenes", "storyboard", "storyboard_manual")
STORYBOARD_MODES = ("storyboard", "storyboard_manual")

INT_KEYS = {k for k, v in DEFAULTS.items() if isinstance(v, int) and not isinstance(v, bool)}
BOOL_KEYS = {k for k, v in DEFAULTS.items() if isinstance(v, bool)}


def normalize(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for key, value in (data or {}).items():
        if key not in DEFAULTS or value is None:
            continue
        if key in BOOL_KEYS:
            out[key] = bool(value)
        elif key in INT_KEYS:
            try:
                out[key] = int(value)
            except (TypeError, ValueError):
                continue
        else:
            out[key] = str(value)
    out["threads"] = max(1, min(20, out["threads"]))
    out["script_concurrency"] = max(1, min(10, out["script_concurrency"]))
    out["account_max_chats"] = max(1, min(10, out["account_max_chats"]))
    out["vs_num_scenes"] = max(2, min(12, out["vs_num_scenes"]))
    out["vs_num_videos"] = max(1, min(10, out["vs_num_videos"]))
    out["max_image_rounds"] = max(1, min(10, out["max_image_rounds"]))
    out["video_attempts"] = max(1, min(6, out["video_attempts"]))
    out["muse_retries"] = max(0, min(10, out["muse_retries"]))
    out["vs_muse_clip_seconds"] = max(3, min(10, out["vs_muse_clip_seconds"]))
    if out["vs_muse_mode"] not in ("block", "shot"):
        out["vs_muse_mode"] = "block"
    if "image_mode" not in (data or {}):
        out["image_mode"] = "product" if out["skip_images"] else "scenes"
    if out["image_mode"] not in IMAGE_MODES:
        out["image_mode"] = "scenes"
    out["skip_images"] = out["image_mode"] == "product"
    if out["video_engine"] not in ("muse", "dola"):
        out["video_engine"] = "muse"
    if out["dola_duration"] not in DOLA_DURATIONS:
        out["dola_duration"] = 0
    out["dola_max_images"] = max(1, min(12, out["dola_max_images"]))
    out["voice_temperature"] = max(10, min(200, out["voice_temperature"]))
    out["voice_speed"] = max(70, min(150, out["voice_speed"]))
    out["voice_volume"] = max(10, min(300, out["voice_volume"]))
    out["voice_original_volume"] = max(0, min(100, out["voice_original_volume"]))
    out["vs_max_tokens"] = max(2000, min(64000, out["vs_max_tokens"]))
    return out


def load_settings() -> dict[str, Any]:
    try:
        return normalize(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(data: dict[str, Any]) -> dict[str, Any]:
    settings = normalize(data)
    SETTINGS_PATH.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    return settings


def public_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Settings for the browser: secrets are never sent back, only whether they are set."""
    out = dict(settings)
    for name in SECRET_KEYS:
        key = out.get(name) or ""
        out[name] = ""
        out[f"{name}_set"] = bool(key)
        out[f"{name}_hint"] = ("…" + key[-4:]) if len(key) > 8 else ""
    return out


def dola_duration(settings: dict[str, Any], script_seconds: int) -> int:
    """Dola renders 10, 15 or 30 s: the chosen length, else the shortest one that still fits the
    whole script (a 20 s script -> 30 s; squeezing it into 15 s makes the motion rushed)."""
    if settings.get("dola_duration") in DOLA_DURATIONS:
        return settings["dola_duration"]
    return next((d for d in DOLA_DURATIONS if d >= script_seconds), DOLA_DURATIONS[-1])
