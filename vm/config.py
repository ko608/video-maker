"""설정 저장·불러오기 — 키와 모델 이름은 settings.json 한 곳에 보관합니다 (GitHub에는 올라가지 않음)."""
import json, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / "settings.json"
PROJECTS = ROOT / "projects"
MUSIC = ROOT / "music"
CHANNELS = ROOT / "channels"

def _default_font():
    if sys.platform.startswith("win"):
        for f in [r"C:\Windows\Fonts\malgunbd.ttf", r"C:\Windows\Fonts\malgun.ttf"]:
            if os.path.exists(f):
                return f
    for f in ["/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
              "/System/Library/Fonts/AppleSDGothicNeo.ttc"]:
        if os.path.exists(f):
            return f
    bundled = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts", "NotoSansKR-Black-subset.otf")
    return bundled if os.path.exists(bundled) else ""

DEFAULTS = {
    "google_api_key": "",
    "anthropic_api_key": "",
    # 모델 이름 — 바뀌면 설정 화면에서 고칠 수 있습니다
    "claude_model": "claude-sonnet-5",
    "gemini_text_model": "gemini-3.8-flash",          # 유튜브 영상 분석
    "gemini_image_model": "gemini-nano-banana-2.1",   # 나노바나나 (이미지)
    "gemini_tts_model": "gemini-3.8-flash-tts",  # 나레이션 목소리
    "veo_model": "veo-3.1-fast-generate-preview",      # 대사 영상 (Veo)
    "tts_voice": "Kore",
    "tts_style": "차분하지만 긴장감 있는 40대 한국 여성 내레이터처럼, 또박또박 자연스럽게 읽어 주세요",
    "font_path": _default_font(),
    "music_volume": 0.35,   # 배경음악 음량 (0~1). 나레이션이 나올 땐 자동으로 더 작아집니다
    "subtitle_size": 92,
    "subtitle_y": 0.62,     # 자막 높이 (0=맨 위, 1=맨 아래). 쇼츠는 화면 중간보다 조금 아래(아래 1/3은 유튜브 글에 가려져서 0.66 넘지 않게)
    "video_seconds": 8,
    "image_size": "2K",
    "brighten": 2,          # 완성 영상 밝기 보정 (0~10)
    "art_style": "반실사 일러스트",
}

def load():
    data = dict(DEFAULTS)
    if SETTINGS.exists():
        try:
            data.update(json.loads(SETTINGS.read_text(encoding="utf-8")))
        except Exception:
            pass
    # 구글이 새 사용자에게 막은 옛 모델(2.5 등)은 자동으로 새 기본값으로 바꿈
    for k in ("gemini_text_model", "gemini_image_model", "gemini_tts_model"):
        if str(data.get(k, "")).startswith("gemini-2.5") or data.get(k) == "gemini-flash-latest":
            data[k] = DEFAULTS[k]
    if float(data.get("subtitle_y", 0.62)) == 0.55 and not data.get("_suby_v2"):   # 예전 기본값 0.55 → 0.62 (얼굴·턱을 가려서 조금 아래로)
        data["subtitle_y"] = 0.62
    if data.get("brighten") == 5 and not data.get("_brighten_v2"):   # 예전 기본값 5 → 2 (너무 뿌옇게 나와서)
        data["brighten"] = 2
    if int(data.get("subtitle_size", 92)) < 92 and not data.get("_subsize_v2"):   # 자막이 작다고 해서 76 → 92
        data["subtitle_size"] = 92
    data["_subsize_v2"] = True
    if not data.get("font_path") or not os.path.exists(str(data["font_path"])):   # 다른 컴퓨터로 옮겨 글꼴 경로가 없으면 → 기본 굵은 한글 글꼴
        data["font_path"] = _default_font()
    return data

def save(data):
    SETTINGS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

for d in (PROJECTS, MUSIC):
    d.mkdir(exist_ok=True)
