"""영상 자판기 — 대표님 전용 영상 자동 제작 프로그램 (쇼츠 1단계)
실행: 실행하기.bat 더블클릭 → 인터넷 창이 열립니다."""
import json, os, re, shutil, subprocess, sys, time
from datetime import datetime
from pathlib import Path

import streamlit as st
from vm.soften import soften
_T0 = time.time()

sys.path.insert(0, str(Path(__file__).parent))
from vm import config, ai, assemble, yt  # noqa: E402

st.set_page_config(page_title="영상 자판기", page_icon="🎬", layout="wide")
# 크롬 자동 번역 막기 — 번역이 켜지면 화면이 꼬여 컷이 두 번 보이거나(중복) 순서가 뒤섞이고 removeChild 오류가 남
import streamlit.components.v1 as _cmp
_cmp.html("""<script>
const d = window.parent.document, h = d.documentElement;
h.setAttribute('lang', 'ko'); h.setAttribute('translate', 'no'); h.classList.add('notranslate');
if (!d.querySelector('meta[name=google]')) { const m = d.createElement('meta'); m.name = 'google'; m.content = 'notranslate'; d.head.appendChild(m); }
</script>""", height=0)
cfg = config.load()

st.markdown("""<style>
.stApp{background:linear-gradient(180deg,#FFF6D6 0%,#FFE6EE 100%);}
h1,h2,h3{color:#5E1813}
.stButton>button{font-size:18px;font-weight:700}
</style>""", unsafe_allow_html=True)
st.title("🎬 영상 자판기")
@st.cache_resource(show_spinner=False)
def _version():
    try:
        import subprocess
        return subprocess.run(["git", "log", "-1", "--format=%cd", "--date=format:%m월 %d일 %H:%M"],
                              cwd=str(config.ROOT), capture_output=True, text=True, timeout=5).stdout.strip() or _file_ver()
    except Exception:
        return _file_ver()


def _file_ver():
    try:      # git을 못 부를 때는 프로그램 파일이 바뀐 시각으로
        import datetime as _dt
        return _dt.datetime.fromtimestamp(Path(__file__).stat().st_mtime).strftime("%m월 %d일 %H:%M") + " (파일)"
    except Exception:
        return "?"
st.caption(f"잘 되는 영상 링크 → 분석 → 우리식 대본 → 재료 → 완성 영상까지  ·  버전: {_version()}")


# ---------------- 도우미 ----------------
@st.cache_data(show_spinner=False, max_entries=300)
def _small(path_str, mtime, width=360):
    """미리보기용 작은 그림 (원본 2K를 그대로 띄우면 컴퓨터가 무거워짐)"""
    from PIL import Image as _I
    import io
    im = _I.open(path_str).convert("RGB")
    im.thumbnail((width, width * 2))
    b = io.BytesIO(); im.save(b, "JPEG", quality=80)
    return b.getvalue()


@st.cache_data(show_spinner=False, max_entries=800)
def _img_sig(name, size, data):
    """그림 지문: 작은 흑백 모양(dHash) + 색 분포"""
    from PIL import Image as _I
    import io
    im = _I.open(io.BytesIO(data)).convert("RGB")
    g = im.convert("L").resize((17, 16))
    px = list(g.getdata())
    bits = [px[r * 17 + c] > px[r * 17 + c + 1] for r in range(16) for c in range(16)]
    small = im.resize((8, 8))
    col = [v // 32 for p_ in small.getdata() for v in p_]
    return bits, col, im.size[0] / max(1, im.size[1])


def _similar(a, b):
    bits_a, col_a, r_a = a
    bits_b, col_b, r_b = b
    if abs(r_a - r_b) > 0.05:
        return False
    ham = sum(x != y for x, y in zip(bits_a, bits_b))          # 256비트 중 다른 칸 수
    cdiff = sum(abs(x - y) for x, y in zip(col_a, col_b)) / len(col_a)
    return ham < 70 and cdiff < 0.9


@st.cache_data(show_spinner=False, max_entries=400)
def _upload_thumb(name, size, data):
    from PIL import Image as _I
    import io
    im = _I.open(io.BytesIO(data)).convert("RGB"); im.thumbnail((140, 250))
    b = io.BytesIO(); im.save(b, "JPEG", quality=70)
    return b.getvalue()


def show_small(box, path, caption=None):
    path = Path(path)
    box.image(_small(str(path), path.stat().st_mtime), caption=caption, width="stretch")


def safe_unlink(where, f):
    """파일 지우기 — 다른 프로그램(동영상 플레이어·탐색기 미리보기)이 열고 있으면 윈도우가 막으므로 알기 쉽게 알려 줌"""
    try:
        Path(f).unlink()
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        where.error(f"'{Path(f).name}' 파일을 다른 프로그램이 열고 있어서 못 지웠어요. 그 영상을 연 플레이어·탐색기 미리보기를 닫고 다시 눌러 주세요.")
        return False
    except Exception as e:
        where.error(f"못 지웠어요: {e}")
        return False


def new_upload(key, up):
    """같은 파일을 화면이 바뀔 때마다 다시 저장하지 않게"""
    if up is None:
        return False
    sig = f"{up.name}:{up.size}"
    if st.session_state.get("_up_" + key) == sig:
        return False
    st.session_state["_up_" + key] = sig
    return True


def slot_from_name(name):
    """파일 이름에서 자리 읽기: c02 → 2, c02-2 / c02_2 → '2-2', v03 → 영상 3 (못 찾으면 None)"""
    import re as _re
    m = _re.search(r"(?<![a-z0-9])([cv])[_\- ]?(\d{1,3})(?:[_\- ](\d)(?![0-9a-z]))?(?![0-9])", Path(name).stem.lower())   # 뒤에 붙는 플로우 임의 글자(c05_3d69…)는 무시
    if not m:
        return None
    no = int(m.group(2))
    if m.group(1) == "v":
        return no
    return f"{no}-{m.group(3)}" if m.group(3) and m.group(3) in ("2", "3") else no


def seq_slots(data):
    """그림 자리를 차례대로: [ '2', '2-2', '2-3', '4', … ] → 그림 번호 c01, c02, c03, c04 …"""
    out = []
    for c in data.get("cuts", []):
        if c["kind"] != "image":
            continue
        n_ = int(c["no"])
        out.append(str(n_))
        out += [f"{n_}-{k_}" for k_ in range(2, 2 + len(c.get("shots") or []))]
    return out


def seq_no(data, slot):
    """자리('4-2') → 그림 번호(5) — 차례 번호 방식일 때만"""
    try:
        return seq_slots(data).index(str(slot)) + 1
    except ValueError:
        return None


def vseq_list(data):
    """대사 영상 컷 번호를 차례대로 [1, 5, 7 …] → 영상 번호 v01, v02, v03 …"""
    return [int(c["no"]) for c in data.get("cuts", []) if c["kind"] == "video"]


def vtag(data, no):
    """컷 번호 → 플로우 영상 이름. 새 프로젝트(vnaming=seq)는 v01, v02 … 차례로, 예전 프로젝트는 컷 번호 그대로"""
    no = int(no)
    if data.get("vnaming") == "seq":
        lst = vseq_list(data)
        if no in lst:
            return f"v{lst.index(no) + 1:02d}"
    return f"v{no:02d}"


def slot_of(name, data):
    """파일 이름 → 자리. 차례 번호 방식(c01, c02 …)이면 번호를 자리로 바꿔 줌"""
    sl = slot_from_name(name)
    import re as _re
    m_ = _re.search(r"(?<![a-z0-9])([cv])[_\- ]?\d", Path(name).stem.lower())
    if sl is not None and isinstance(sl, int) and m_ and m_.group(1) == "v" and data.get("vnaming") == "seq":   # v03 → 세 번째 대사 영상 컷
        lst = vseq_list(data)
        return lst[sl - 1] if 1 <= sl <= len(lst) else None
    if sl is None or data.get("naming") != "seq":
        return sl
    if isinstance(sl, int) and m_ and m_.group(1) == "c":
        lst = seq_slots(data)
        if 1 <= sl <= len(lst):
            v = lst[sl - 1]
            return int(v) if "-" not in v else v
        return None
    return sl


def channels():
    out = {}
    for f in sorted(config.CHANNELS.glob("*.json")):
        c = json.loads(f.read_text(encoding="utf-8"))
        out[c["name"]] = c
    return out


YT_KEY_HELP = """1. **console.cloud.google.com** 접속 (구글 AI Studio 키를 만든 그 구글 계정)
2. 위쪽 프로젝트 고르기 → AI Studio 키를 만든 프로젝트 선택
3. 검색창에 **YouTube Data API v3** → **사용(Enable)** 누르기
4. 그러면 구글 키로 바로 돼요. 안 되면 **API 및 서비스 → 사용자 인증 정보 → API 키 만들기**로 새 키를 만들어 위 칸에 넣으세요.
- 무료이고 하루 1만 점까지 써요 (터진 영상 찾기 한 번에 약 300~500점)."""


def projects():
    return sorted([p for p in config.PROJECTS.iterdir() if (p / "script.json").exists() and not p.name.startswith("_")],
                  reverse=True)


def load_script(p):
    d = json.loads((p / "script.json").read_text(encoding="utf-8"))
    vs = d.get("video_seconds")
    if not vs:   # 10초 기능 전에 만든 프로젝트도 채널 설정(오늘이 쇼츠 10초)을 따름
        vs = ({c_["id"]: c_ for c_ in channels().values()}.get(d.get("channel"), {}) or {}).get("video_seconds", 8)
    ai.CLIP_SEC = int(vs)
    return ai.clean_upload(d)   # 유튜브가 거부하는 태그 길이·기호 미리 정리


def save_script(p, data):
    (p / "script.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def safe_name(s):
    return re.sub(r'[\\/:*?"<>|]', "", s)[:30].strip() or "제목없음"


def open_folder(p):
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(p))
        elif sys.platform == "darwin":
            subprocess.run(["open", str(p)])
    except Exception:
        pass


def cut_file(p, no):
    for f in sorted((p / "재료").glob(f"{no:02d}.*")):
        return f
    return None


LOOK_EN = ("All people are adults aged 20 or older (no children, no teenagers, no school uniforms). Each person wears clothes in one vivid, eye-catching signature color that differs from the others (e.g. bright pink, vivid blue, sunny yellow, fresh green — never dull grey, beige or black), the same outfit in every scene. "
           "All people look about 5 to 10 years younger than their stated age, pleasant ordinary everyday faces (fictional people, not idol-like, not resembling any celebrity, with small natural individual features), neat and tidy: "
           "clean well-groomed hair, clear healthy skin with fine natural texture (not airbrushed), faces in razor-sharp focus, fresh clean well-fitting clothes with no stains or wrinkles. "
           "The face and its emotion are the subject: frame tightly so the face fills most of the picture; "
           "the background is real but softly out of focus (shallow depth of field), bright, clean and simple, "
           "while the people stay crisp and sharp"
           " Flashback and old-memory scenes must be just as bright and clear as present-day scenes: bright daylight, clean vivid natural colors — never sepia, black-and-white, faded yellowed film, dark night-like lighting, haze or heavy vignette; show the past only through era-appropriate clothes, hairstyles, props and buildings.")
LOOK_KO = ("모든 인물은 20세 이상 성인(아이·청소년·교복 금지). 인물마다 서로 다른 또렷하고 선명한 대표 색 옷(진분홍·쨍한 파랑·노랑·초록 등, 회색·베이지·검정 같은 흐린 색 금지)을 장면마다 똑같이. "
           "인물은 설정 나이보다 5~10살 젊어 보이게, 호감 가는 평범한 동네 사람 얼굴(지어낸 일반인 — 아이돌·연예인처럼 생기지 않게, 누구와도 닮지 않게, 사람마다 작은 개성), 단정하고 깔끔하게(정돈된 머리, 맑지만 뭉개지지 않은 자연스러운 피부결, 얼굴은 초점이 딱 맞게 선명하게, 얼룩·구김 없는 깨끗한 옷). "
           "주인공은 얼굴 표정과 감정 — 얼굴이 화면 대부분을 채우게 가깝게, 배경은 밝고 깨끗하게, 카메라 초점이 인물에 맞아 뒤는 부드럽게 흐려진 느낌(그림처럼 뭉개지 말 것), 인물만 또렷하게"
           ". 옛날 회상 장면도 어둡거나 칙칙하게(세피아·흑백·누렇게 바랜 색·밤처럼 어두운 화면·안개·비네팅) 하지 말고, 지금 장면처럼 밝고 맑은 낮 햇살에 선명한 색으로 — 옛날 느낌은 시대에 맞는 옷·머리·소품·건물로만 낸다")
ART_STYLES = {
    "반실사 일러스트": ("Realistic semi-real style, about 75 percent realistic: real human facial structure and proportions, "
                  "realistic eyes, nose and skin, like a bright, polished Korean TV drama still shot in tack-sharp focus with a high-end camera — crisp, high-detail faces (sharp eyes with catchlights, defined eyelashes and eyebrows, fine natural skin texture, crisp hair strands), no soft focus, no blur, no beauty-filter smoothing, no haze; clothes and background "
                  "are smooth and tidy, not painterly, no brush strokes. NOT anime, NOT cartoon, NOT webtoon, no big anime eyes, no outlines; "
                  "the person is crisp and sharp with good contrast, background evenly lit — no glow, no bloom, no haze",
                  "밝고 깨끗한 한국 TV 드라마 장면 같은 반실사(얼굴·피부는 실제 사람처럼 자연스럽게, 초점이 딱 맞은 선명한 고화질 — 눈동자·속눈썹·눈썹·머리카락·자연스러운 피부결까지 또렷하게, 뽀샵 뭉개짐·흐림·뿌연 느낌 금지 — 붓 그림·일러스트 느낌 금지, 거칠고 칙칙한 실사 사진도 금지), "
                  "애니메이션·만화·웹툰 느낌 금지, 인물은 윤곽이 또렷하고 선명하게, 배경 빛 번짐·뿌연 느낌 없이"),
    "깔끔한 드라마 사진풍": ("Clean polished Korean TV drama still photo: smooth even skin, no grit, no film grain, tidy simple background",
                     "깔끔한 드라마 사진풍(선명한 고화질, 얼굴 초점 정확, 지저분한 배경 없이)"),
    "웹툰풍": ("Korean webtoon art style: clean line art, bright flat colors, expressive faces, simple backgrounds",
            "한국 웹툰 그림체(깔끔한 선, 밝은 색, 표정이 풍부하게, 단순한 배경)"),
}


def art_style(cfg):
    en, ko = ART_STYLES.get(cfg.get("art_style", "반실사 일러스트"), ART_STYLES["반실사 일러스트"])
    return en + ". " + LOOK_EN, ko + ". " + LOOK_KO


EXTRA = ["b", "c"]   # 그림 컷의 두 번째·세 번째 화면 파일: 02_b.png, 02_c.png


def extra_files(p, no):
    out = []
    for t in EXTRA:
        f = sorted((p / "재료").glob(f"{int(no):02d}_{t}.*"))
        if f:
            out.append(f[0])
    return out


def lock_ctx(data, video=False):
    """장면마다 인물 목소리·배경·열쇠 물건이 바뀌지 않게 매 컷 문구에 똑같이 붙이는 고정 설명"""
    out = []
    if (data.get("cast") or data.get("characters") or "").strip():   # 옷 색·머리·얼굴이 컷마다 바뀌는 것 방지 — 맨 앞에
        out.append("CHARACTER LOCK (each person must look IDENTICAL in every image and clip — same face, same hairstyle and hair color, "
                   "same glasses/mole, same outfit in exactly the same single color; never change, swap or recolor clothes): "
                   + (data.get("characters") or "").strip() + (f" [{data['cast'].strip()}]" if (data.get("cast") or "").strip() else "") + ".")
    if (data.get("setting") or "").strip():
        out.append(f"SETTING (the same place in every scene unless this scene clearly says otherwise; same room, same furniture, same light): {data['setting'].strip()}.")
    if (data.get("props") or "").strip():
        out.append(f"KEY PROP (must look exactly identical in every scene — same shape, color, size, cracks): {data['props'].strip()}.")
    if video and (data.get("voices") or "").strip():
        out.append(f"VOICES (each person keeps exactly this same voice in every clip; never change a person's voice, age or accent): {data['voices'].strip()}.")
    return " ".join(out)


def video_frames(p):
    """대사 영상(mp4)에서 썸네일용 장면 한 장씩 뽑기 (영상 40% 지점, 이미 뽑았으면 다시 안 뽑음)"""
    import subprocess
    for v in (p / "재료").glob("*.mp4"):
        if not v.stem.isdigit():
            continue
        out = p / "재료" / f"{v.stem}_영상장면.jpg"
        if out.exists() and out.stat().st_mtime >= v.stat().st_mtime:
            continue
        try:
            dur = 4.0
            try:
                r = subprocess.run([assemble.ffmpeg_exe(), "-i", str(v)], capture_output=True, text=True)
                import re as _re
                m = _re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
                if m:
                    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            except Exception:
                pass
            subprocess.run([assemble.ffmpeg_exe(), "-y", "-v", "error", "-ss", f"{dur * 0.4:.2f}", "-i", str(v),
                            "-frames:v", "1", "-q:v", "2", str(out)], check=True, capture_output=True)
        except Exception:
            pass


def scene_pics(p):
    """썸네일 후보 그림 (기준 그림 제외) — 컷 그림·추가 화면·첫 장면·영상에서 뽑은 장면·썸네일 전용"""
    video_frames(p)
    return sorted([x for x in (p / "재료").iterdir() if x.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                   and "기준" not in x.name], key=lambda x: x.name)


def make_thumbs(p, data, fmt, picks=None):
    """썸네일 A·B — 둘 다 글씨는 아래, 서로 다른 핵심 장면 2곳"""
    assemble.set_format(fmt)
    pics = scene_pics(p)
    if picks:
        chosen = [x for x in picks if x]
    else:
        chosen = [Path(x) for x in data.get("thumb_scenes", []) if Path(x).exists()]
        if len(chosen) < 2:
            chosen = []
            try:     # AI가 대본을 보고 핵심 장면 2곳(컷)을 고름 — 몇 원
                for no in ai.pick_key_scenes(cfg, data):
                    f_ = cut_file(p, no)
                    if f_ is None or f_.suffix.lower() in (".mp4", ".mov"):
                        st_ = list((p / "재료").glob(f"{no:02d}_영상장면.*")) + list((p / "재료").glob(f"{no:02d}_첫장면.*"))
                        f_ = st_[0] if st_ else None
                    if f_ is not None:
                        chosen.append(f_)
            except Exception:
                pass
        special = [x for x in pics if x.stem == "썸네일전용"]
        if special and special[0] not in chosen:
            chosen = special + chosen
        scenes = [x for x in pics if x.stem != "썸네일전용"]
        for x in [scenes[len(scenes) * 2 // 3] if scenes else None, scenes[0] if scenes else None]:
            if len(chosen) >= 2:
                break
            if x is not None and x not in chosen:
                chosen.append(x)
    chosen = (chosen + chosen[:1])[:2] if chosen else [None, None]
    data["thumb_scenes"] = [str(x) for x in chosen if x]
    save_script(p, data)
    return assemble.thumbnails(p, data.get("thumbnail", []), chosen, cfg)


def thumb_prompt(data, fmt, style):
    """썸네일 전용 그림: 주인공 얼굴 크게, 밝게, 아래쪽은 글씨 자리"""
    hook = " / ".join(x for x in data.get("thumbnail", []) if x)
    where = ("face in the upper half of the frame, lower 40% kept simple for big text"
             if fmt != "longform" else "face on the right half, left side and bottom kept simple for big text")
    return (f"YouTube thumbnail photo. Close-up from the chest up of the MAIN CHARACTER: the face is very large, "
            f"forehead to chin about 50 percent of the frame height, eyes sharp with catchlights so the emotion reads in the pupils, face centered horizontally (never cut off at the edge), {where}. "
            "Other characters may appear small and softly blurred behind. "
            f"Strong clear emotion that fits this hook: '{hook}' (shock, tears, anger or surprise). "
            "Very bright high-key lighting, bright clean background softly blurred, vivid but natural colors, "
            "sharp eyes. Ordinary everyday Korean person with a natural face. " + art_style(cfg)[0] + ". "
            f"Characters: {data.get('characters','')}. Keep the setting's era as in the story. "
            "One single image, no collage, no text, no watermark.")


def make_thumb_image(p, data, fmt):
    ch = {c_["id"]: c_ for c_ in channels().values()}.get(data.get("channel"), {})
    aspect = "16:9" if fmt == "longform" else "9:16"
    ref = p / "재료" / "인물기준.png"
    out = p / "재료" / "썸네일전용.png"
    ai.make_image(cfg, thumb_prompt(data, fmt, ch.get("visual_style", "")), out, aspect=aspect,
                  ref=ref if ref.exists() else None)
    return out


class Log:
    def __init__(self):
        self.box = st.empty(); self.lines = []
    def __call__(self, s):
        self.lines.append(str(s)); self.box.code("\n".join(self.lines[-14:]))


# 탭 대신 고르기 버튼 — 고른 화면만 그려서 가볍게 (st.tabs는 네 화면을 매번 다 그림)
PAGES = ["① 분석·대본", "② 재료 만들기", "③ 완성 영상", "📈 터진 영상·이탈", "⚙️ 설정"]
page = st.radio("화면", PAGES, horizontal=True, label_visibility="collapsed", key="page")
st.divider()
_T1 = time.time()

# ================= ① 분석·대본 =================
if page == "① 분석·대본":
    chs = channels()
    ch_name = st.selectbox("우리 채널", list(chs))
    ch = dict(chs[ch_name])
    if ch.get("lang") == "ja":   # 일본 채널(오누리 등)은 언어를 고를 것 없이 늘 일본어
        st.caption("🌏 말하는 언어: 🇯🇵 일본어 — 이 채널은 일본어 전용이에요.")
        is_ja_ = True
    else:
        _lang = st.radio("🌏 말하는 언어", ["🇰🇷 한국어", "🇯🇵 일본어 (日本語)"], horizontal=True, key="vm_lang",
                         help="일본어: 대사·나레이션·자막·제목·태그를 일본어로 쓰고, 칸마다 한국어 뜻을 같이 보여 줘요. 플로우·목소리도 일본어로 말해요.")
        is_ja_ = _lang.startswith("🇯🇵")
    if is_ja_:
        ch["lang"] = "ja"
        st.caption("🇯🇵 일본어 영상 — 대본 표에 '뜻(한국어)' 칸이 같이 나와요. 대표님이 한국어 대본을 넣으면 내용은 그대로 두고 일본어로 옮겨 줘요.")
        if str(ch.get("id", "")).startswith("oneuli"):
            up = dict(ch.get("upload", {}))
            up["description_tail"] = "生年月日だけで見る韓国式サジュの無料鑑定は👉 sajujapangi.com/ja"
            up["base_tags"] = "韓国占い,四柱推命,サジュ,韓国式サジュ,オヌリ仙女,占い,運勢,干支占い,相性占い,開運,韓国好き,推し活,shorts"
            up["pinned_tail"] = "あなたの干支をコメントしてね💬 オヌリ仙女がひとこと占います"
            ch["upload"] = up
    if str(ch.get("id", "")).startswith("oneuli") and not is_ja_:   # 오늘이 선녀: 올릴 곳에 따라 마지막 멘트만 바꿈
        dest = st.radio("📍 어디에 올릴 영상인가요? (마지막 멘트가 달라져요)",
                        ["유튜브·인스타 — 사주자판기 사이트로", "네이버 클립 — 스마트스토어 상품으로"], horizontal=True, key="oneuli_dest")
        if dest.startswith("네이버"):
            end = ("[마지막 멘트 — 네이버 클립용, 위 규칙보다 우선] 마지막 컷은 '사주자판기'라는 말을 쓰지 않고 "
                   "'더 자세한 내 풀이는 아래 연결된 상품에서 받아 보세요.'로 끝낸다. 사이트 주소·다른 앱 이름도 말하지 않는다.")
            ch["rules"] = [r.replace("'내 사주가 궁금하면 사주자판기에서 확인해 보세요'", "'더 자세한 내 풀이는 아래 연결된 상품에서 받아 보세요'")
                            .replace("'내 관상은 사주자판기에서 사진 한 장으로 확인해 보세요'", "'더 자세한 내 풀이는 아래 연결된 상품에서 받아 보세요'")
                            .replace("사주자판기에서 사진 한 장으로 확인해 보세요.", "더 자세한 내 풀이는 아래 연결된 상품에서 받아 보세요.")
                            .replace("사주자판기에서 확인해 보세요.", "더 자세한 내 풀이는 아래 연결된 상품에서 받아 보세요.") for r in ch["rules"]] + [end]
            up = dict(ch.get("upload", {}))   # 설명·태그에서도 사이트 주소·사주자판기 빼고 스토어 상품 안내로
            up["base_tags"] = up.get("base_tags", "").replace("사주자판기,", "").replace("AI관상,", "")
            up["description_tail"] = "더 자세한 내 사주 풀이는 아래 연결된 상품(한아름커머스)에서 받아 보세요."
            up.pop("pinned_tail", None)
            ch["upload"] = up
    if ch.get("format") == "longform":
        mins = st.select_slider("⏱ 영상 길이 (분)", options=[5, 8, 10, 15, 20, 25, 30], value=10,
                                help="길수록 그림·목소리 개수가 늘어 비용과 만드는 시간이 늘어요")
        ch["cuts"] = max(10, round(mins * 60 / 34))          # 장면 1개 ≈ 30~35초 (나레이션 200~260자)
        ch["minutes"] = mins
        ch["chapters"] = 3 if mins < 12 else 4 if mins <= 22 else 5 if mins <= 30 else 6   # 15~20분 = 4구간
        ch["chapter_videos"] = int(ch.get("chapter_videos", 2))                                # 구간마다 대사 영상 2컷
        st.caption(f"→ 장면 약 {ch['cuts']}개, {ch['chapters']}개 구간으로 써요. 맨 앞 대사 영상 {ch.get('opening_videos', 3)}컷 + "
                   f"구간마다 대사 영상 {ch['chapter_videos']}컷. "
                   f"(자동 그림이면 대략 {ch['cuts'] * 70:,}~{ch['cuts'] * 130:,}원)")
    elif ch.get("fixed_cuts"):   # 구성이 정해진 채널 (예: 오늘이 선녀 1인 쇼츠)
        vs_ = int(ch.get("video_seconds", 8))
        ai.CLIP_SEC = vs_
        if ch.get("length_options"):
            secs_ = st.radio("⏱ 쇼츠 길이", [f"{x}초" for x in ch["length_options"]], horizontal=True,
                             index=0, key="oneuli_len", help=f"대사 영상 한 컷이 {vs_}초라 길이 ÷ {vs_} = 컷 수예요")
            n_ = int(secs_[:-1]) // vs_
            ch["cuts"] = n_
            if n_ != 3:
                mids_ = f"2~{n_ - 1}컷" if n_ > 3 else "2컷"
                ch["rules"] = list(ch["rules"]) + [
                    f"[이번 길이 우선 적용 — 위의 3컷 구성보다 우선] 전체 {n_}컷, 모두 kind \"video\"({vs_}초 대사 영상). "
                    f"1컷은 후킹(위 1컷 규칙), {mids_}은 사주·관상 풀이를 한 단계씩 깊게 이어 간다 — 컷마다 새 정보 하나(이유 → 구체적 예 → 작은 반전 → 숨은 팁 순서로), 앞 컷 말을 되풀이하지 않는다. "
                    f"{n_}컷(마지막)은 위 3컷(마무리) 규칙대로 끝낸다. 컷 수는 반드시 {n_}개, 컷마다 표정·몸짓·카메라 각도를 다르게."]
            st.caption(f"🎬 대사 영상 {n_}컷 × {vs_}초 = 약 {n_ * vs_}초 (오늘이 선녀 혼자, 빠른 말투).")
        else:
            st.caption(f"🎬 이 채널은 {ch['cuts']}컷 × {vs_}초 대사 영상으로 고정이에요 (약 {ch['cuts'] * vs_}초, 빠른 말투).")
    else:
        mode = st.radio("🎬 구성", ["올영상 (전부 대사 영상)", "섞기 (1·3·5 영상 + 그림·나레이션)"], horizontal=True,
                        help="올영상: 인물들이 대사를 주고받는 영상 컷으로만 — 플로우 영상 개수가 늘어요")
        secs = st.radio("⏱ 쇼츠 길이", ["약 60초", "약 90초", "약 120초", "약 150초", "약 170초"], horizontal=True,
                        help="유튜브 쇼츠는 3분까지 올릴 수 있어요 — 170초(2분 50초)면 여유 있게 들어가요")
        allv = mode.startswith("올영상")
        sec_n = int(secs[2:-1])
        st.session_state["draft_secs"] = sec_n
        n = round(sec_n / 8) if allv else sec_n // 10   # 올영상은 컷마다 8초
        if allv:
            ch["cuts"] = n
            twist = round(n * 2 / 3)
            ch["rules"] = list(ch["rules"]) + [
                f"[올영상 구성 — 위 규칙보다 우선] 전체 {n}컷 모두 kind \"video\"(대사 영상). 그림+나레이션 컷과 narration은 쓰지 않는다 — 이야기는 오직 인물들의 대사로만 전한다. "
                "대사 컷은 모두 8초 — 컷마다 대사를 띄어쓰기 포함 22~32자로(또렷하게 말할 수 있는 길이). 한 컷 안에서 두 사람이 주고받아도 된다(line=먼저 말하는 사람, line2=받아치는 사람, speaker2·speaker2_en). 두 사람 이상이 주고받게 — 말 → 상대의 반응 → 다시 말, 한 사람이 연달아 길게 말하지 않는다. "
                "1컷은 갈등이 바로 터지는 첫마디(설명 금지). 이야기의 열쇠 물건(봉투, 사진, 반지, 음식 등 주제에 맞는 것)이 대사와 화면에 반복해 나온다. "
                f"작은 반전·의문은 3~4컷마다, 큰 반전은 {twist}컷 무렵 한마디로 터뜨린다. "
                f"[결말은 꼭 보여 줄 것] 반전 뒤 마지막 3~4컷({n - 3}~{n}컷)은 '결과'를 보여 준다: ① 숨은 이유·진실이 드러나는 결정적 한마디 ② 그 말을 들은 사람의 감정 반응(눈물·웃음·놀람) ③ 이야기의 열쇠 물건이 다시 나오며 상황이 바뀐 모습(예: 봉투를 다시 건넴, 사진을 함께 봄) ④ 여운이 남는 마무리 한마디. "
                "궁금한 채로 끊거나 '무슨 소리인가' 같은 질문으로 끝내지 말 것 — 보는 사람이 결말까지 알고 만족해야 한다(채널 마무리 나레이션 규칙은 무시). "
                f"컷 수는 반드시 {n}개 — 모자라게 쓰지 말 것. "
                "화면은 말하는 사람 얼굴 클로즈업을 기본으로, 3~4컷에 한 번은 두 사람이 함께 보이는 허리 위 투샷이나 어깨 너머 샷, 반전 컷은 듣는 사람의 놀란 얼굴. "
                "characters에는 인물마다 끝까지 바뀌지 않는 대표 옷·색·소품을 정해 적고(예: 연보라 니트, 남색 체크 셔츠), 반전 뒤에는 옷이나 소품 하나를 바꿔 변화를 보여 줄 수 있다(예: 남편이 앞치마를 두름)."]
            if str(ch.get("id", "")).startswith("oneuli"):   # 오늘이 선녀 채널: 혼자 풀이·설명
                ch["rules"].append("[오늘이 선녀 채널 — 위 올영상 규칙보다 우선] 모든 대사 컷은 오늘이 선녀 혼자 카메라를 보고 말한다 — 사연을 들려주고 사주로 풀어 설명. 상대역·주고받기·투샷·듣는 사람 반응 컷 없음(line2 비움). 컷마다 표정(안타까움·놀람·미소)과 큰 몸짓(손바닥 펴 보이기, 손가락으로 짚기, 몸 기울이기 — 손에는 아무것도 들지 않음)을 바꿔 지루하지 않게. 배경과 금 비녀 머리 장식은 매 컷 똑같이.")
            else:
                ch["rules"].append("[인물 최소화] 등장인물은 2명(많아야 3명)으로.")
        nvid_ = (n + 1) // 2; nimg_ = max(1, n // 2)
        _per = max(8, (sec_n - nvid_ * 8) / nimg_)          # 그림 컷 하나에 쓸 수 있는 초
        nar_lo, nar_hi = int(_per * 5 * 0.85), int(_per * 5 * 1.05)
        if not allv and n == ch.get("cuts", 6):
            ch["rules"] = list(ch["rules"]) + [f"[길이 맞추기 — 위 글자 수 규칙보다 우선] 나레이션은 컷마다 {nar_lo}~{nar_hi}자(1초에 약 5자, 영상 전체 약 {sec_n}초)."]
        if allv:
            pass
        elif n != ch.get("cuts", 6):
            ch["cuts"] = n
            twist = round(n * 2 / 3)
            ch["rules"] = list(ch["rules"]) + [
                f"[이번 길이 우선 적용] 전체 {n}컷: 홀수 컷(1·3·5…)은 대사 영상(모두 8초, 22~32자), 짝수 컷은 이미지 + 나레이션({nar_lo}~{nar_hi}자 — 나레이션은 1초에 약 5자라 이보다 길면 영상이 {sec_n}초를 넘어요). "
                f"위 규칙의 '6컷'·'4컷 반전'은 무시하고, 큰 반전은 {twist}컷 무렵, 작은 반전·의문은 3컷마다 넣는다. "
                "마지막 컷 나레이션 마무리 문장 규칙은 그대로 지킨다."]
        # ---- 쇼츠 대사 영상은 최대 7컷 (플로우 영상 개수·비용 제한) — 넘으면 나머지는 그림 + 나레이션 ----
        nv_ = n if allv else (n + 1) // 2
        if nv_ > ai.MAX_SHORT_VIDEOS:
            mv = ai.MAX_SHORT_VIDEOS
            ni_ = max(1, round((sec_n - mv * 8) / 12))
            per_ = (sec_n - mv * 8) / ni_
            lo_, hi_ = int(per_ * 5 * 0.85), int(per_ * 5 * 1.05)
            ch["cuts"] = mv + ni_
            ch["rules"] = list(ch["rules"]) + [
                f"[대사 영상은 최대 {mv}컷 — 위의 모든 컷 구성 규칙(올영상 포함)보다 우선] 전체 {mv + ni_}컷 가운데 kind \"video\"(8초 대사 영상)는 정확히 {mv}컷, "
                f"나머지 {ni_}컷은 kind \"image\"(그림 + 나레이션, 컷마다 {lo_}~{hi_}자 — 1초에 약 5자, 영상 전체 약 {sec_n}초). "
                "대사 영상은 갈등이 터지는 첫 컷, 반전의 진짜 이유를 말하는 컷, 결말 한마디처럼 가장 뜨거운 순간에 쓰고, 그 사이 흐름은 나레이션(인물 대사를 “둥근 따옴표”로 넣어도 됨)으로 잇는다. "
                "대사 영상과 그림 컷을 고르게 섞는다."]
            st.caption(f"🎬 대사 영상은 최대 {mv}컷이라, {sec_n}초는 대사 영상 {mv}컷 + 그림·나레이션 {ni_}컷으로 만들어요.")
    if is_ja_:   # 일본어 규칙은 맨 뒤에 붙여서 앞의 한국어 글자 수·표기 규칙보다 우선
        ja_rule_ = ai.JA_RULE
        if int(ch.get("video_seconds", 8)) >= 10:   # 10초 대사 컷은 일본어 글자 수를 늘림
            ja_rule_ = ja_rule_.replace("8초 대사 컷은 일본어 26~36자(빠른 말투 채널은 최대 40자)", "10초 대사 컷은 일본어 42~52자(빠른 말투로 10초를 꽉 채우는 길이)")
        ch["rules"] = list(ch["rules"]) + [ja_rule_] + ([ai.JA_ONEULI_END] if str(ch.get("id", "")).startswith("oneuli") else [])
    url = st.text_input("잘 되는 영상 유튜브 링크 (없으면 비워 두고 아래 주제만 써도 됩니다)", key="ref_url")
    vfile = st.file_uploader("📱 또는 영상 파일 올리기 — 인스타 릴스·네이버 클립·틱톡은 휴대폰에 저장한 mp4를 여기에",
                             type=["mp4", "mov", "m4v", "webm"], key="ref_video")
    has_src = bool(url.strip()) or vfile is not None
    use = st.radio("🔗 링크 영상을 어떻게 쓸까요?",
                   ["🎭 따라 만들기 — 원본 형식(사람 수·장면 수·길이) 그대로, 주제만 바꾸기",
                    "🧩 참고만 — 구조·리듬만 빌려서 새 이야기"],
                   key="link_use", help="따라 만들기: 조회수 터진 상황극을 장면 순서대로 따라가되 대사는 같은 뜻의 새 문장으로 써요 (그대로 베끼면 유튜브가 재사용 콘텐츠로 막아요)")
    follow = use.startswith("🎭")
    cast = ""
    if follow:
        CASTS = {
            "원본 출연자 그대로 (얼굴·옷만 새로)": "",
            "오늘이 선녀로 — 원본 주인공(혼자 말하는 영상이면 그 한 사람)을 오늘이 선녀로": "원본의 주인공(혼자 카메라 보고 말하는 영상이면 그 한 사람, 상황극이면 상담·조언·해결을 맡는 사람)을 '오늘이 선녀'로 바꾼다 — 30대 후반의 평범하고 단정한 한국 여성(연예인 같지 않은 일반인 얼굴), 갸름한 얼굴, 가운데 가르마에 낮게 쪽진 머리와 금 비녀, 잔꽃무늬 자주색(와인색) 비단 저고리에 흰 동정·흰 끝동, 같은 자주색 치마, 따뜻한 눈빛과 또렷한 말투. 사주·운세 이야기로 상황을 풀어 준다. 나머지 인물은 원본 역할 그대로 얼굴·옷만 새로.",
            "직접 쓰기": None,
        }
        new_topic = st.text_input("📝 바꿀 주제 (형식은 원본 그대로, 내용만 이 주제로)", key="follow_topic",
                                  placeholder="예: 2027년 말띠 운세 / 이름에 이 글자 있으면 재물운 / 궁합 안 좋은 띠")
        if ch.get("format") == "longform":
            flen = st.selectbox("⏱ 따라 만들기 길이", ["원본 길이 그대로"] + [f"{m}분" for m in [5, 8, 10, 15, 20, 25, 30]], key="follow_len",
                                help="원본 흐름·장면 순서는 그대로 두고 길이만 늘리거나 줄여요")
            if flen != "원본 길이 그대로":
                fm = int(flen[:-1])
                ch["cuts"] = max(10, round(fm * 60 / 34)); ch["minutes"] = fm
                ch["chapters"] = 3 if fm < 12 else 4 if fm <= 22 else 5 if fm <= 30 else 6
                st.caption(f"따라 만들기 길이: 약 {fm}분 (위 '영상 길이' 칸 대신 이 값을 써요)")
            else:
                st.caption("따라 만들기 길이: 원본 영상 길이 그대로 (위 '영상 길이' 칸은 쓰지 않아요)")
        else:
            flen = st.selectbox("⏱ 따라 만들기 길이", ["원본 길이 그대로", "약 60초", "약 90초", "약 120초", "약 150초", "약 170초"], key="follow_len",
                                help="원본 흐름·장면 순서는 그대로 두고 길이만 늘리거나 줄여요")
            if flen != "원본 길이 그대로":
                st.session_state["draft_secs"] = int(flen[2:-1])
            st.caption("따라 만들기에서는 위의 '구성·쇼츠 길이' 선택은 쓰지 않고, 여기서 고른 길이(또는 원본 길이)를 따라가요.")
        cpick = st.selectbox("🎭 출연자", list(CASTS), key="cast_pick")
        cast = CASTS[cpick] if CASTS[cpick] is not None else st.text_input(
            "누구를 누구로 바꿀까요?", key="cast_text",
            placeholder="예: 식당 사장 → 60대 국밥집 할머니(초록 앞치마) / 진상 손님 → 40대 남자(남색 점퍼)")
    # ---- 💡 한 단어 → 주제 후보 3~4개 뽑기 ----
    k1, k2 = st.columns([3, 1])
    kw = k1.text_input("💡 한 단어만 넣어도 주제를 뽑아 드려요", placeholder="예: 국밥, 보험, 반찬, 진상, 김장")
    k2.write(""); k2.write("")
    if k2.button("주제 뽑기 (누를 때마다 새 6개)", width="stretch"):
        try:
            with st.spinner("주제 후보 만드는 중…"):
                done_ = [x.name.split("_", 2)[-1] for x in projects()][:40]     # 이미 만든 이야기 제목은 피하기
                st.session_state["ideas"] = ai.suggest_topics(cfg, ch, kw, avoid=done_)
        except Exception as e:
            st.error(f"오류: {e}")
    ideas = st.session_state.get("ideas") or []
    if ideas:
        pick = st.radio("마음에 드는 주제를 고르세요 (고르면 아래 '주제·메모' 칸에 들어가요)",
                        ["(고르지 않음)"] + [f"[{i.get('frame','')}] {i['title']} — {i['twist']} → {i.get('ending','')}" for i in ideas], key="idea_pick")
        if pick != "(고르지 않음)" and st.session_state.get("_last_pick") != pick:
            st.session_state["_last_pick"] = pick
            it = ideas[[f"[{i.get('frame','')}] {i['title']} — {i['twist']} → {i.get('ending','')}" for i in ideas].index(pick)]
            st.session_state["topic_box"] = f"{it['title']}. 반전: {it['twist']}. 결말: {it.get('ending','')}"
    topic = st.text_area("주제·메모 (선택) — 예전에 만든 이야기 줄거리를 통째로 붙여 넣어도 돼요 (롱폼으로 키워 줘요)",
                         placeholder="예: 시어머니가 며느리 몰래 들어 둔 보험. / 또는 붕어빵 시리즈 줄거리 전체",
                         height=160, key="topic_box")

    flen_ = st.session_state.get("follow_len", "원본 길이 그대로") if follow else ""
    flen_ = "" if flen_ == "원본 길이 그대로" else flen_
    wtopic = topic   # 대본 쓸 때 넘길 주제 (따라 만들기면 '바꿀 주제'를 앞에)
    if follow and st.session_state.get("follow_topic", "").strip():
        wtopic = st.session_state["follow_topic"].strip() + ("\n" + topic if topic.strip() else "")
    c1, c2 = st.columns(2)
    if c1.button("🔍 분석하고 대본 만들기", type="primary", width="stretch"):
        log = Log()
        try:
            analysis = ""
            if has_src:
                log("영상 분석 중… (1~2분)" if not follow else "영상 장면 설계도 뽑는 중… (1~2분)")
                vpath = None
                if vfile is not None:
                    import tempfile
                    vpath = Path(tempfile.gettempdir()) / ("ref_" + re.sub(r"[^A-Za-z0-9._-]", "_", vfile.name or "video.mp4"))
                    vpath.write_bytes(vfile.getvalue())
                analysis = ai.analyze_youtube(cfg, url, topic, follow=follow, video_path=vpath)
                st.session_state["analysis"] = analysis
                st.session_state["analysis_follow"] = follow
            log("우리식 대본 쓰는 중… (1분 안팎)" if not (follow and has_src) else "같은 흐름으로 인물·대사 바꿔 쓰는 중… (1분 안팎)")
            st.session_state["draft"] = ai.write_script(cfg, ch, analysis, wtopic, follow=follow and has_src, cast=cast, length=flen_)
            st.session_state["draft_channel"] = ch["id"]
            log("완료! 아래에서 확인하고 고친 뒤 저장하세요.")
        except Exception as e:
            st.error(f"오류: {e}")
    if c2.button("🔁 대본만 다시 쓰기", width="stretch"):
        try:
            with st.spinner("다시 쓰는 중…"):
                st.session_state["draft"] = ai.write_script(cfg, ch, st.session_state.get("analysis", ""), wtopic,
                                                            follow=follow and st.session_state.get("analysis_follow", False), cast=cast, length=flen_)
        except Exception as e:
            st.error(f"오류: {e}")

    with st.expander("📝 내 제목·대본 통째로 넣기 (우리 형식으로 다듬기 / 글 그대로)"):
        my_title = st.text_input("제목 (있으면)", key="my_title")
        my_text = st.text_area("대본 전체 붙여 넣기 — 대사·나레이션 그대로 쓰여요",
                               height=260, key="my_text",
                               placeholder="예)\n아들: 엄마 생신인데 또 엄마가 계산해?\n(나레이션) 그날 저녁, 식당 안은 조용해졌습니다…")
        mode_ = st.radio("어떻게 쓸까요?", ["우리 형식으로 다듬기 (줄거리·핵심 대사는 살리고, 컷 수·길이·대사 길이·마무리 문장을 채널 규칙에 맞게)",
                                         "글 그대로 쓰기 (한 글자도 안 바꾸고 컷만 나누기)"], key="my_mode")
        if st.button("✂️ 이 대본으로 만들기", type="primary", disabled=not my_text.strip()):
            try:
                with st.spinner("만드는 중… (짧은 대본 1~2분 · 롱폼 대본은 장별로 나눠 동시에 만들어 2~4분, 창을 닫지 마세요)"):
                    if mode_.startswith("우리 형식"):
                        topic_ = ("[원본 대본 — 이 이야기의 줄거리·인물·핵심 대사·반전은 그대로 살리고, "
                                  "채널 규칙(컷 수, 컷별 구성, 대사 길이, 나레이션 길이, 화면 원칙, 마지막 문장)에 맞게 다시 쓸 것. "
                                  "원본 대사 중 좋은 말은 최대한 살려 쓴다]\n"
                                  + (f"제목: {my_title}\n" if my_title else "") + my_text)
                        d_ = ai.write_script(cfg, ch, "", topic_)
                        if my_title:
                            d_["title_options"] = [my_title] + [t for t in d_.get("title_options", []) if t != my_title][:2]
                        st.session_state["draft"] = d_
                    else:
                        st.session_state["draft"] = ai.script_from_text(cfg, ch, my_title, my_text)
                    st.session_state["draft_channel"] = ch["id"]
                st.success("완료! 아래에서 확인하고 고친 뒤 저장하세요.")
            except Exception as e:
                st.error(f"오류: {e}")

    if st.session_state.get("analysis"):
        with st.expander("🎬 원본 장면 설계도 (따라 만들기)" if st.session_state.get("analysis_follow") else "📊 영상 분석 보고서 (장점·단점·적용점)", expanded=False):
            st.markdown(st.session_state["analysis"])

    d = st.session_state.get("draft")
    if d:
        st.subheader("✍️ 대본 (칸을 눌러 바로 고칠 수 있어요)")
        cuts = st.data_editor(d["cuts"], num_rows="fixed", width="stretch",
                              column_config={"no": "컷", "chapter": "장", "kind": "종류(video/image)", "line": "대사",
                                             "speaker": "누가", "speaker_en": "말하는 사람(영어)", "narration": "나레이션", "visual": "장면 묘사(영어)",
                                             "line_ko": "대사 뜻(한국어)", "line2_ko": "받는 대사 뜻", "narration_ko": "나레이션 뜻(한국어)"})
        a, b = st.columns(2)
        title = a.selectbox("제목", d.get("title_options", ["제목"]))
        tags = b.text_input("태그 (한 줄)", d.get("tags", ""))
        desc = st.text_area("설명", d.get("description", ""), height=110)
        pinned = st.text_input("고정 댓글", d.get("pinned_comment", ""))
        th = st.text_input("썸네일 문구 (| 로 3줄 구분)", " | ".join(d.get("thumbnail", [])))
        chars = st.text_input("등장인물 외모 (영어 — 모든 장면에 똑같이 들어감)", d.get("characters", ""))
        if st.button("💾 이 대본으로 프로젝트 만들기", type="primary"):
            name = datetime.now().strftime("%m%d_%H%M_") + safe_name(title)
            p = config.PROJECTS / name
            (p / "재료").mkdir(parents=True, exist_ok=True)
            data = dict(d, cuts=list(cuts), title=title, tags=tags, description=desc, pinned_comment=pinned,
                        thumbnail=[x.strip() for x in th.split("|")], characters=chars,
                        channel=st.session_state.get("draft_channel", ch["id"]),
                        analysis=st.session_state.get("analysis", ""), naming="seq", vnaming="seq",
                        target_sec=st.session_state.get("draft_secs"))   # 그림 c01, c02 … · 영상 v01, v02 … 차례 번호
            save_script(p, data)
            st.success(f"저장했어요 → ② 재료 만들기 탭으로 가세요. (폴더: {p.name})")

# ================= ② 재료 만들기 =================
if page == "② 재료 만들기":
    ps = projects()
    if not ps:
        st.info("먼저 ① 탭에서 대본을 저장하세요.")
    else:
        p = st.selectbox("프로젝트", ps, format_func=lambda x: x.name, key="p2")
        with st.expander("🗑 이 프로젝트 취소(지우기)"):
            st.caption("지운 프로젝트는 projects/_지운프로젝트 폴더로 옮겨져요. 실수로 지웠으면 거기서 다시 꺼내면 돼요.")
            if st.checkbox(f"'{p.name}' 프로젝트를 정말 지울게요", key=f"del_ok_{p.name}"):
                if st.button("🗑 프로젝트 지우기", type="primary", key="del_proj"):
                    import shutil
                    trash = config.PROJECTS / "_지운프로젝트"
                    trash.mkdir(exist_ok=True)
                    dest = trash / p.name
                    if dest.exists():
                        shutil.rmtree(dest)
                    shutil.move(str(p), str(dest))
                    st.success("지웠어요.")
                    st.rerun()
        data = load_script(p)
        fmt = data.get("format", "shorts")
        aspect = "16:9" if fmt == "longform" else "9:16"
        ratio_ko = "가로 16:9" if fmt == "longform" else "세로 9:16"
        chs_by_id = {c["id"]: c for c in channels().values()}
        style = art_style(cfg)[0] + ". " + chs_by_id.get(data.get("channel"), {}).get("visual_style", "vertical 9:16, no text")
        if ai.lang_of(data) == "ko":
            with st.expander("🇯🇵 이 대본을 일본어 영상으로 바꾸기 (대사·나레이션·제목·태그만 일본어로, 장면 그림은 그대로)"):
                st.caption("이미 만든 그림은 그대로 쓰고, 말하는 글만 일본어로 바꿔요. 한국어 원문은 '뜻' 칸에 남아요. 대사 영상은 플로우에서 새 문구로 다시 만들어야 해요.")
                if st.button("🇯🇵 일본어로 바꾸기", key="to_ja"):
                    with st.spinner("일본어로 옮기는 중… (1분 안팎)"):
                        data = ai.translate_script_ja(cfg, data)
                        save_script(p, data)
                    st.success("일본어로 바꿨어요. 아래 플로우 문구가 'LANGUAGE: JAPANESE ONLY'로 바뀌었어요.")
                    st.rerun()
        elif ai.korean_left(data):   # 일본어 영상인데 한국어로 남은 컷이 있음 → 그 칸만 일본어로
            _left = [str(c["no"]) for c in data.get("cuts", []) if any(ai.is_ko(c.get(k)) for k in ("line", "line2", "narration"))]
            st.warning("⚠️ 일본어 영상인데 한국어로 남은 곳이 있어요 (대사·제목·설명·고정 댓글)"
                       + (f" — 컷 {', '.join(_left)}" if _left else "") + ". 이대로 두면 그 컷은 플로우·목소리가 한국어로 말해요.")
            if st.button("🇯🇵 한국어로 남은 곳만 일본어로 바꾸기", key="fix_ja"):
                with st.spinner("남은 한국어를 일본어로 옮기는 중…"):
                    data = ai.translate_script_ja(cfg, data, only_korean=True)
                    save_script(p, data)
                st.success("바꿨어요. 바뀐 대사 컷은 아래 새 플로우 문구로 영상을 다시 만들어 올려 주세요.")
                st.rerun()
        st.markdown("**방법 A — 자동(API, 유료)**: 버튼 하나로 이미지·대사 영상을 만듭니다.  \n"
                    "**방법 B — 플로우(무료)**: 아래 문구를 플로우에 넣어 만든 뒤, 컷마다 파일을 올리세요.")
        # ---- 👤 등장인물 기준 그림: 모든 컷에서 같은 사람 나오게 ----
        ref = p / "재료" / "인물기준.png"
        _chref = chs_by_id.get(data.get("channel"), {}).get("ref_image")
        _chref_p = (config.CHANNELS / _chref) if _chref else None
        if _chref_p and _chref_p.exists() and not ref.exists():   # 채널에 고정 인물 그림이 있으면 자동으로 씀
            ref.parent.mkdir(parents=True, exist_ok=True)
            ref.write_bytes(_chref_p.read_bytes())
        st.markdown("### 👤 등장인물 기준 그림 (모든 컷 같은 사람)")
        rc1, rc2 = st.columns([3, 2])
        rc1.caption("주인공들을 가로 16:9 한 장에 칸을 나눠 한 사람씩 담은 그림 1장. 자동 그림은 이걸 보고 같은 얼굴로 그리고, "
                    "플로우에서는 이 그림을 '참고 이미지(재료)'로 넣으면 같은 사람이 나와요.")
        if rc1.button("👤 기준 그림 만들기 (1장, 수십 원)"):
            try:
                with st.spinner("기준 그림 만드는 중…"):
                    ai.make_image(cfg, f"Character reference sheet in WIDE 16:9 landscape: the frame is divided into equal vertical panels side by side, "
                                       f"ONE panel per main character, left to right in the order listed, each panel a chest-up portrait with a large clear face "
                                       f"(face fills the upper half of its panel, eyes open), facing camera, plain bright background, thin white gaps between panels, "
                                       f"every person fully inside their own panel (nobody cut off, no cropping of heads or shoulders). {data.get('characters','')}. "
                                       "Ordinary Korean people with natural, pleasant faces, looking 5-10 years younger than described, neat and clean, each in their own vivid outfit color. "
                                       "Bright, airy, high-key lighting, no text, no names, no labels. ART STYLE (must follow): " + art_style(cfg)[0] + ".",
                                  ref, aspect="16:9")   # 여러 명을 세로 한 장에 넣으면 잘리고 흐려짐 → 기준 그림은 항상 가로로 칸을 나눠서
            except Exception as e:
                st.error(f"오류: {e}")
        rc1.text_area("플로우에서 기준 그림 만들 문구 (무료)",
                      f"{art_style(cfg)[1]}. 가로 16:9 한 장을 등장인물 수만큼 세로 칸으로 똑같이 나누고(칸 사이 얇은 흰 줄), 칸마다 한 사람씩 왼쪽부터 순서대로 — "
                      f"각 칸에 가슴 위 상반신(얼굴이 칸 위쪽 절반을 채울 만큼 크게, 눈 뜨고), 정면, 밝고 단순한 배경, 머리·어깨가 칸 밖으로 잘리지 않게, "
                      f"실제 나이보다 젊고 깔끔하게, 사람마다 옷 색 또렷하게, 글자·이름 없이. 등장인물: {data.get('characters','')}", height=110, key="ref_flow")
        upr = rc1.file_uploader("또는 플로우에서 만든 인물 그림 올리기", type=["png", "jpg", "jpeg", "webp"], key="ref_up")
        if new_upload(f"{p.name}_ref", upr):
            ref.write_bytes(upr.getbuffer())
        if ref.exists():
            show_small(rc2, ref, caption="인물 기준 그림")
            rc2.download_button("⬇ 기준 그림 받기 (플로우에 넣기)", ref.read_bytes(), file_name="인물기준.png",
                                mime="image/png", key="dl_ref")
            if _chref_p and rc2.button("📌 이 그림을 채널 고정 인물로 저장 (다음 영상부터 자동)", key="pin_ref"):
                _chref_p.write_bytes(ref.read_bytes())
                st.success("저장했어요. 이 채널로 새로 만드는 영상은 이 인물 그림을 자동으로 씁니다.")
        st.divider()
        colA, colB = st.columns(2)
        mode_video = colA.checkbox("대사 영상도 자동으로 (구글 Omni — 유료, 1컷 수백 원)", value=False)
        make_still = colA.checkbox("대사 컷 '첫 장면 그림'도 만들기 (플로우 시작 이미지용 — 1장 수십~백여 원)", value=False)
        colA.caption("둘 다 끄면: 그림 컷(2·4·6)만 만들어요. 대사 컷은 플로우에서 만들어 올리세요 (가장 저렴)")
        if colB.button("⚡ 빠진 재료 전부 자동으로 만들기", type="primary", width="stretch"):
            log = Log()
            # 그림 컷은 4장씩 동시에 만들기 (한 장씩 차례로 하면 너무 오래 걸림)
            from concurrent.futures import ThreadPoolExecutor, as_completed
            jobs = {}
            with ThreadPoolExecutor(max_workers=4) as pool:
                for c in data["cuts"]:
                    no = int(c["no"])
                    if c["kind"] != "image":
                        continue
                    shots = [("", c["visual"])] + [(t, v) for t, v in zip(EXTRA, c.get("shots") or [])]
                    for tag, vis in shots:
                        target = p / "재료" / (f"{no:02d}.png" if not tag else f"{no:02d}_{tag}.png")
                        if (not tag and cut_file(p, no)) or (tag and list((p / "재료").glob(f"{no:02d}_{tag}.*"))):
                            continue
                        base = (f"Scene {no}: {vis}. Style: {style}. Characters: {data.get('characters','')}. {lock_ctx(data)} "
                                "Ordinary everyday Korean people with average, natural faces, light natural makeup, "
                                "tidy look. ONE single scene in one frame — no collage, no panels, no split screen, no comic layout. "
                                "The reference image is ONLY for faces, hair and clothing colors: do NOT copy its pose, line-up, panels, white gaps, landscape framing or plain background; "
                                "show only the people this scene mentions, in this scene's place and action, close-up. " + ai.IMAGE_RULES_EN)
                        jobs[pool.submit(ai.make_image, cfg, base, target, aspect, ref)] = f"{no}{'-' + tag if tag else ''}"
                log(f"그림 {len(jobs)}장을 4장씩 동시에 만드는 중…")
                done_n = 0
                for fu in as_completed(jobs):
                    done_n += 1
                    try:
                        fu.result(); log(f"  ✔ 컷 {jobs[fu]} 완료 ({done_n}/{len(jobs)})")
                    except Exception as e:
                        log(f"  ✖ 컷 {jobs[fu]} 실패: {e}")
            for c in data["cuts"]:
                no = int(c["no"])
                if cut_file(p, no) or c["kind"] == "image":
                    continue
                base = (f"Scene {no}: {c['visual']}. Style: {style}. Characters: {data.get('characters','')}. {lock_ctx(data)} "
                        "Ordinary everyday Korean people with average, natural faces, light natural makeup, "
                        "tidy look. ONE single scene in one frame — no collage, no panels, no split screen, no comic layout. "
                                "The reference image is ONLY for faces, hair and clothing colors: do NOT copy its pose, line-up, panels, white gaps, landscape framing or plain background; "
                                "show only the people this scene mentions, in this scene's place and action, close-up. " + ai.IMAGE_RULES_EN)
                try:
                    if c["kind"] == "image":
                        log(f"컷 {no}: 이미지 만드는 중")
                        ai.make_image(cfg, base, p / "재료" / f"{no:02d}.png", ref=ref, aspect=aspect)
                    else:
                        if not (mode_video or make_still):
                            continue
                        still = p / "재료" / f"{no:02d}_첫장면.png"
                        if not still.exists():
                            log(f"컷 {no}: 첫 장면 그림 만드는 중 (플로우 시작 이미지용)")
                            ai.make_image(cfg, base + f". The speaker ({c.get('speaker_en') or c.get('speaker','')}) is in the foreground, "
                                          "face very close to the camera, filling most of the frame, eyes sharp and expressive, about to speak.", still, ref=ref, aspect=aspect)
                        if not mode_video:
                            continue
                        log(f"컷 {no}: 대사 영상 만드는 중 (1~3분)")
                        # 대사·말하는 사람을 맨 앞에 못 박기 (컷마다 대사가 같아지거나 엉뚱한 사람이 말하는 것 방지)
                        two = bool((c.get("line2") or "").strip())
                        vprompt = (f"DIALOGUE — the ONLY words spoken in this {ai.video_seconds_for()}-second clip, in {ai.LANG_EN[ai.lang_of(data)]}, exactly once, word for word: "
                                   f"\"{c['line']}\". "
                                   f"SPEAKER: {c.get('speaker_en') or c.get('speaker','')}. "
                                   + (f"Then the other person replies, word for word: \"{c['line2']}\". SECOND SPEAKER: {c.get('speaker2_en') or c.get('speaker2','')}. "
                                      "Only these two people speak, one after the other, never at the same time; everyone else stays silent. "
                                      if two else "Only this person moves their lips and speaks; every other person stays completely silent with mouth closed. ") +
                                   "Do not add any other lines. "
                                   f"Scene {no}: {c['visual']}. Characters: {data.get('characters','')}. {lock_ctx(data, video=True)} {style}. "
                                   + ("Over-the-shoulder two-shot, both faces clearly visible and close, " if two else "Tight close-up on the speaker's face (face fills most of the frame, eyes sharp). ")
                                   + "Detailed facial acting: eyebrows, eyes and mouth corners change clearly with each emotion; big expressive gestures (open palms, leaning toward the camera, hand to mouth in surprise, pointing). "
                                   + ai.acting(c, en=True, solo=str(data.get('channel','')).startswith('oneuli')) + " "
                                   + "Natural lip sync, no background music. ABSOLUTELY NO TEXT: no subtitles, no captions, no Korean or English letters, no signs or labels anywhere in the frame.")
                        ai.make_video(dict(cfg, video_seconds=ai.video_seconds_for(c.get("line"))), soften(vprompt), p / "재료" / f"{no:02d}.mp4", first_frame=still, aspect=aspect, log=log)
                except Exception as e:
                    log(f"컷 {no} 실패: {e}")
            log("끝! 아래에서 확인하세요.")
        st.divider()

        # ---- 컷마다 목소리·배경·물건이 바뀌지 않게 고정 설명 ----
        with st.expander("🔒 인물 모습·목소리·배경·열쇠 물건 고정 (장면이 자연스럽게 이어지게)", expanded=not (data.get("cast") and data.get("setting"))):
            st.caption("여기 적힌 설명이 모든 그림·대사 영상 문구에 똑같이 붙어요. 컷마다 목소리가 바뀌거나, 방이 달라지거나, 물건 모양이 바뀌는 걸 막아 줘요.")
            lc = st.text_area("인물 고정표 — 사람마다 머리·얼굴 표시·옷 색 (한국어, 플로우 문구 줄마다 붙어요)", data.get("cast", ""), height=80, key="lock_cast",
                              placeholder="며느리=30대·긴 생머리 낮게 묶음·눈 밑 점·노란 니트 / 시어머니=60대·짧은 회색 파마·금테 안경·진분홍 카디건")
            lv = st.text_area("인물별 목소리 (영어)", data.get("voices", ""), height=90, key="lock_voices")
            ls = st.text_area("고정 배경 — 장소 1~2곳 (영어)", data.get("setting", ""), height=70, key="lock_setting")
            lp = st.text_area("열쇠 물건 (영어, 없으면 빈칸)", data.get("props", ""), height=60, key="lock_props")
            lc1, lc2 = st.columns(2)
            if lc1.button("💾 고정 설명 저장", key="lock_save"):
                data.update(cast=lc.strip(), voices=lv.strip(), setting=ls.strip(), props=lp.strip()); save_script(p, data); st.success("저장했어요."); st.rerun()
            if lc2.button("✨ 대본 보고 자동으로 채우기 (몇 원)", key="lock_fill"):
                try:
                    with st.spinner("대본 읽고 고정 설명 쓰는 중…"):
                        ai.fill_locks(cfg, data)
                    save_script(p, data); st.success("채웠어요. 필요하면 고쳐서 저장하세요."); st.rerun()
                except Exception as e:
                    st.error(f"오류: {e}")

        # ---- 플로우(무료) 한 번에: 전체 문구 + 한꺼번에 올리기 ----
        short_ = [int(c["no"]) for c in data["cuts"] if c["kind"] == "video" and 0 < len(ai.full_line(c)) < ai.short_line_for()]
        if short_:
            st.warning(f"대사 컷 {short_} 의 대사가 {ai.short_line_for()}자보다 짧아서 {ai.video_seconds_for()}초 영상에 빈 시간이 남아요.")
            if st.button("✍️ 짧은 대사를 22~32자로 늘리기 (뜻은 그대로, 주고받기로도, 몇 원)"):
                try:
                    with st.spinner("대사 늘리는 중…"):
                        ai.fix_short_lines(cfg, data)
                    save_script(p, data)
                    st.success("대사를 늘렸어요. 플로우 영상 문구에도 바로 반영돼요.")
                    st.rerun()
                except Exception as e:
                    st.error(f"오류: {e}")
        if data.get("format", "shorts") != "longform" and any(c.get("kind") == "image" for c in data.get("cuts", [])):
            est_s = ai.short_seconds(data)
            tgt_s = int(data.get("target_sec") or 0)
            if not tgt_s and est_s > 75:   # 목표 길이를 저장하기 전에 만든 프로젝트
                tgt_s = st.selectbox("이 쇼츠의 목표 길이", [60, 90, 120, 150, 170], index=2, format_func=lambda x: f"약 {x}초", key=f"tgt_{p.name}")
            msg_ = f"⏱ 예상 길이 약 {int(est_s // 60)}분 {int(est_s % 60)}초" + (f" (목표 {tgt_s}초)" if tgt_s else "")
            if tgt_s and est_s > tgt_s * 1.15:
                st.warning(msg_ + " — 목표보다 길어요. 나레이션이 길어서예요.")
                if st.button(f"✂️ 나레이션 줄여서 약 {tgt_s}초로 맞추기 (줄거리·대사는 그대로, 몇십 원)"):
                    try:
                        import json as _js
                        (p / "script_줄이기전.json").write_text(_js.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                        with st.spinner("나레이션 줄이는 중…"):
                            ai.trim_narration(cfg, data, tgt_s)
                        save_script(p, data)
                        st.success(f"줄였어요 → 예상 약 {int(ai.short_seconds(data))}초. 나레이션 목소리는 ③에서 다시 만들어 주세요.")
                        st.rerun()
                    except Exception as e:
                        st.error(f"오류: {e}")
            else:
                st.caption(msg_)
        if data.get("format") == "longform":
            est = ai.long_minutes(data)
            with st.expander(f"📏 같은 이야기로 길이 늘리기 (지금 대본 약 {est:.0f}분)", expanded=est < 8):
                st.caption("줄거리·결말은 그대로, 원래 장면도 글 그대로 두고 사이사이에 새 장면을 끼워 넣어요. "
                           "이미 만든 그림은 번호만 바뀌어 제자리에 그대로 남고, 새 장면 그림만 플로우에서 더 만들면 돼요. "
                           "(유튜브 중간광고는 8분이 넘어야 넣을 수 있어요)")
                goal = st.slider("목표 길이(분)", 9, 40, max(10, min(40, int(est) * 2 + 2)), key="expand_goal")
                if st.button(f"📏 {goal}분으로 늘리기 (Claude 몇백 원, 1~3분)", type="primary"):
                    try:
                        import json as _js, shutil as _sh
                        (p / "script_늘리기전.json").write_text(_js.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                        chs = {c_["id"]: c_ for c_ in channels().values()}
                        rules = chs.get(data.get("channel"), {}).get("rules", [])
                        with st.spinner("장면 늘리는 중… (창을 닫지 마세요)"):
                            mapping = ai.expand_long(cfg, data, goal, rules)
                        # 재료 파일 번호 옮기기 (뒤에서부터 → 임시 이름 → 새 이름)
                        tmp = p / "재료" / "_옮기는중"
                        tmp.mkdir(exist_ok=True)
                        moved = []
                        for old, new in mapping:
                            if old == new:
                                continue
                            for f in list((p / "재료").glob(f"{old:02d}.*")) + list((p / "재료").glob(f"{old:02d}_*")):
                                rest = f.name[len(f"{old:02d}"):]
                                _sh.move(str(f), str(tmp / f"{new:02d}{rest}"))
                                moved.append(f)
                        for f in tmp.iterdir():
                            _sh.move(str(f), str(p / "재료" / f.name))
                        tmp.rmdir()
                        _sh.rmtree(p / "work", ignore_errors=True)   # 목소리 파일은 번호가 바뀌어 다시 만듦
                        save_script(p, data)
                        newn = [c["no"] for c in data["cuts"] if c.get("new")]
                        st.success(f"약 {ai.long_minutes(data):.0f}분으로 늘렸어요. 새 장면 {len(newn)}개 — 아래 플로우 문구에서 "
                                   "그림이 없는 장면만 만들어 올리면 돼요. (원래 대본은 script_늘리기전.json 에 보관)")
                        st.rerun()
                    except Exception as e:
                        st.error(f"오류: {e}")
        no_shots = [int(c["no"]) for c in data["cuts"] if c["kind"] == "image" and not c.get("shots")]
        if no_shots:
            st.info(f"그림 컷 {no_shots} 은 화면이 1장뿐이라 오래 멈춰 보여요. 아래 버튼을 누르면 "
                    "대본은 그대로 두고 컷마다 '추가 화면 2개'(나레이션 가운데·끝부분에 맞는 장면)를 써 넣어요.")
            if st.button("🪄 그림 컷마다 추가 화면 2개 만들기 (대본 그대로, 몇 원)", type="primary"):
                try:
                    with st.spinner("추가 화면 쓰는 중…"):
                        shots = ai.add_shots(cfg, data)
                    for c in data["cuts"]:
                        if str(c["no"]) in shots and c["kind"] == "image":
                            c["shots"] = [soften(x) for x in shots[str(c["no"])]][:2]
                    save_script(p, data)
                    st.success("추가 화면을 넣었어요. 위 '그림 전체 문구'에 2-2, 2-3번이 생겼어요.")
                    st.rerun()
                except Exception as e:
                    st.error(f"오류: {e}")
        with st.expander("🗑 여러 컷 재료 한꺼번에 지우기"):
            have = [int(c["no"]) for c in data["cuts"]
                    if cut_file(p, int(c["no"])) or (p / "재료" / f"{int(c['no']):02d}_첫장면.png").exists()]
            vids_ = [int(c["no"]) for c in data["cuts"] if c["kind"] == "video" and int(c["no"]) in have]
            imgs_ = [int(c["no"]) for c in data["cuts"] if c["kind"] == "image" and int(c["no"]) in have]
            q1, q2, q3 = st.columns(3)
            if q1.button(f"대사 컷 모두 고르기 {vids_}"):
                st.session_state["del_pick"] = vids_
            if q2.button(f"그림 컷 모두 고르기 {imgs_}"):
                st.session_state["del_pick"] = imgs_
            if q3.button("고르기 지우기"):
                st.session_state["del_pick"] = []
            if st.session_state.pop("_clear_del", False):
                st.session_state["del_pick"] = []
                st.success("지웠어요. 다시 만들거나 올려 주세요.")
            st.session_state["del_pick"] = [x for x in st.session_state.get("del_pick", []) if x in have]
            pick = st.multiselect("지울 컷 (재료가 있는 컷만 나와요)", have, key="del_pick")
            also_still = st.checkbox("대사 컷의 '첫 장면 그림'도 같이 지우기", value=False)
            if pick and st.button(f"🗑 컷 {pick} 재료 지우기", type="primary"):
                for no in pick:
                    for old_f in list((p / "재료").glob(f"{no:02d}.*")) + list((p / "재료").glob(f"{no:02d}_[bc].*")):
                        safe_unlink(st, old_f)
                    st.session_state.pop(f"_up_{p.name}_{no}", None)
                    if also_still:
                        for old_f in (p / "재료").glob(f"{no:02d}_첫장면.*"):
                            old_f.unlink()
                st.session_state["_clear_del"] = True
                st.rerun()
        with st.expander("🔪 여러 칸으로 나온 그림 나누기 (한 장에 장면 2~4개가 위아래로 쌓여 나왔을 때)"):
            st.caption("나눈 그림은 빈 그림 컷에 차례로 들어가요. 가로로 긴 그림은 영상에서 잘리지 않게 "
                       "가운데 크게 놓고 뒤는 흐리게 채워요.")
            sp = st.file_uploader("여러 칸 그림 올리기", type=["png", "jpg", "jpeg", "webp"], key="split_up")
            npan = st.radio("몇 칸인가요?", [2, 3, 4], index=1, horizontal=True, key="split_n")
            if sp is not None and st.button("🔪 나눠서 빈 컷에 넣기"):
                tmp = p / "work"; tmp.mkdir(exist_ok=True)
                src = tmp / ("split_src" + Path(sp.name).suffix.lower()); src.write_bytes(sp.getbuffer())
                pieces = assemble.split_panels(src, int(npan), tmp, "split")
                empties = [int(c["no"]) for c in data["cuts"] if c["kind"] == "image" and not cut_file(p, int(c["no"]))]
                if not empties:
                    empties = [int(c["no"]) for c in data["cuts"] if not cut_file(p, int(c["no"]))]
                put = []
                for pc, no in zip(pieces, empties):
                    (p / "재료" / f"{no:02d}.png").write_bytes(pc.read_bytes()); put.append(no)
                st.success(f"{len(pieces)}장으로 나눠 컷 {put} 에 넣었어요." + ("" if len(put) == len(pieces) else " (빈 컷이 모자라 일부는 안 넣었어요)"))
        with st.expander("🧭 그림이 나레이션과 안 맞아요 (다른 컷 장면이 들어감) — 안 맞는 컷만 찾아 문구 고치기", expanded=False):
            st.caption("그림은 번호(c01, c02 …) 순서대로 제자리에 들어가 있어도, 그 번호의 '그림 문구'가 다른 컷 이야기면 엉뚱해 보여요. "
                       "이 버튼은 컷마다 나레이션과 그림 문구를 비교해서 안 맞는 컷만 문구를 새로 쓰고, 그 컷의 옛 그림은 '재료/_안맞는그림' 폴더로 옮겨요. "
                       "그다음 아래 '그림이 아직 없는 컷만 문구에 넣기'를 켜고 그 컷들만 플로우에서 다시 만들면 돼요.")
            if st.button("🧭 안 맞는 컷 찾아 고치기 (Claude 몇십 원)", key="fix_vis"):
                try:
                    import json as _js, shutil as _sh
                    (p / "script_그림문구고치기전.json").write_text(_js.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    with st.spinner("컷마다 나레이션과 그림 문구를 비교하는 중…"):
                        fixed_ = ai.fix_visuals(cfg, data)
                    if not fixed_:
                        st.success("모든 컷의 그림 문구가 나레이션과 맞아요.")
                    else:
                        bk = p / "재료" / "_안맞는그림"
                        bk.mkdir(exist_ok=True)
                        for n_ in fixed_:
                            for f in list((p / "재료").glob(f"{n_:02d}.*")) + list((p / "재료").glob(f"{n_:02d}_b.*")) + list((p / "재료").glob(f"{n_:02d}_c.*")):
                                _sh.move(str(f), str(bk / f.name))
                        save_script(p, data)
                        st.success(f"컷 {fixed_} 의 그림 문구를 나레이션에 맞게 고쳤어요. 옛 그림은 '_안맞는그림' 폴더로 옮겼어요. "
                                   "아래 '그림이 아직 없는 컷만 문구에 넣기'를 켜면 이 컷들 문구만 나와요. 플로우에서 다시 만들어 올리세요.")
                        st.rerun()
                except Exception as e:
                    st.error(f"오류: {e}")
        st.markdown("### 🆓 플로우로 한 번에 만들기 (무료)")
        common = (f"{ratio_ko}, {art_style(cfg)[1]}, 화면은 밝게(햇살·환한 조명), 배경·건물·옷은 이야기 시대와 장소 그대로(옛날 초가 주막이면 허름한 초가 그대로 — 더 부유하거나 현대식으로 바꾸지 말 것), 각 그림은 그 나레이션 순간의 동작·물건·표정 그대로, 눈은 항상 뜨고 감정이 보이게(눈 감은 얼굴·무표정 금지), 화면 비율에 꽉 차게(위아래·양옆 빈 띠 없이), 뒤는 흐리고 이름 없는 다른 사람 없이, 정지 그림은 열쇠 물건 클로즈업이나 인물 얼굴 클로즈업(멀리서 형체만 보이는 장면 금지), 인물은 옛날 이야기라도 단정하고 깔끔하게, 얼굴은 아주 가깝게(얼굴이 화면을 거의 채우고 눈동자까지 또렷하게 보여 감정이 읽히게), 두 사람이 대화하는 장면이면 서로 마주 보게 — 상대는 카메라 바로 앞에 어깨·뒷머리만 걸쳐 보이고(오버 더 숄더) 주인공 얼굴을 크게(상대가 주인공 뒤쪽에 서 있으면 안 됨), 주변은 흐리고 단순하게(지저분한 물건 없이), 한 장에 한 장면만(여러 칸·분할 화면·콜라주 금지), 글자·자막 없이. 장면마다 볼거리 하나 — 감정이 드러난 큰 얼굴(눈물 고인 눈·놀란 눈·환한 웃음, 무표정 금지) 또는 이야기 속 물건 아주 가까이, 사람 없는 빈 방이나 사람 여럿 보이는 전경 금지. 호감 가는 평범한 일반인 얼굴(실제 나이보다 젊어 보이게, 화장 옅게, "
                  f"자연스러운 피부). 인물 생김새(장면마다 같게, 단 그 장면 줄에 나오는 사람만 그릴 것 — 모두를 한 그림에 세우지 말 것): {data.get('characters','')}")
        lines_all = ["아래 그림들을 순서대로 만들어 줘. 각 그림의 이름(제목)은 줄 맨 앞 [ ] 안의 이름 그대로 지어 줘 (예: c02, c02-2).",
                     "【인물 규칙 — 꼭 지킬 것】 첨부한 '인물 기준 그림'의 사람들만 나온다. 장면마다 같은 얼굴·머리·옷 그대로. "
                     "새로운 주인공을 만들지 말 것. 모든 인물은 한국 사람. 행인·하객 같은 배경 사람은 아주 작고 흐리게(얼굴 안 보이게).",
                     *( [f"【인물 고정표 — 모든 그림에서 옷 색·머리 모양·얼굴(안경·점) 절대 바꾸지 말 것】 {data['cast']}"] if (data.get('cast') or '').strip() else [] ),
                     "【기준 그림 사용법 — 아주 중요】 인물 기준 그림(가로로 칸을 나눠 한 사람씩 그린 그림)은 얼굴·머리·옷 색만 참고하는 자료예요. 기준 그림처럼 칸을 나누거나, 인물들이 일렬로 나란히 서 있는 그림, 전신 그림, 흰 배경 그림은 절대 만들지 말 것. " f"모든 장면 그림은 {ratio_ko} 한 장면으로 화면을 꽉 채울 것(위아래·양옆 흐린 띠나 빈칸 없이). "
                     "각 그림에는 그 줄에 적힌 인물만(보통 1~2명) 나오고, 그 줄에 적힌 장소·행동·표정 그대로 실제 장면으로 — 가까이서 찍은 상반신·얼굴 클로즈업으로.",
                     f"등장인물: {data.get('characters','')}",
                     f"공통: {common}", ""]
        vid_lines = ["아래 대사 영상들을 차례로 만들어 줘. 각 영상 이름은 줄 맨 앞 [ ] 안의 이름 그대로(예: v01). "
                     "모든 인물은 지어낸 평범한 일반인(유명인·연예인·실존 인물 아님, 누구와도 닮지 않은 얼굴). "
                     f"{ratio_ko}, 영상 길이는 번호마다 적힌 초, 말하는 사람 얼굴을 가깝게(눈동자까지), 다른 사람은 말하지 않음, 밝게, 자막·글자 절대 없이. 대화 장면은 두 사람이 서로 마주 보게 — 듣는 사람은 카메라 앞쪽에 어깨 너머로(오버 더 숄더) 걸쳐 보이고 말하는 사람은 그 사람을 보며 말함(듣는 사람이 말하는 사람 뒤에 서 있으면 안 됨). 대사는 또박또박 또렷한 한국어 발음, 말 빠르기는 보통(빨리 몰아치지 않음), 두 사람 말이 겹치지 않게 한 사람씩, 배경음악·효과음 없이 조용한 방. "
                     "모든 영상은 평범한 대화가 아니라 드라마 클라이맥스 장면처럼 — 감정을 실은 말투, 큰 몸동작, 움직이는 카메라(번호마다 적힌 연출 그대로).",
                     *( [f"【인물 고정표 — 옷 색·머리 모양·얼굴 절대 바꾸지 말 것】 {data['cast']}"] if (data.get('cast') or '').strip() else [] ),
                     *( [f"【모든 영상에 똑같이 — 목소리·배경·물건이 바뀌면 안 됨】 {lock_ctx(data, video=True)}"] if lock_ctx(data, video=True) else [] ), ""]
        if str(data.get('channel', '')).startswith('oneuli') and fmt != "longform":   # 오늘이 1인 쇼츠: 머리말도 짧게
            vid_lines = (["Make the clips below in order, each named exactly as its [ ] tag. Each continues from the attached reference image of the same woman. Japanese speech only.", ""]
                         if ai.lang_of(data) == "ja" else
                         ["아래 영상들을 차례로 만들어 줘. 이름은 줄 맨 앞 [ ] 안 그대로. 모두 첨부한 기준 그림 속 같은 여성이 이어서 말하는 영상.", ""])
        elif ai.lang_of(data) == "ja":   # 일본어 영상: 맨 앞을 영어로 '일본어로만' — 한국어 문구면 플로우가 한국어로 말해 버림
            vid_lines = [f"Make the following dialogue clips in order. Name each clip exactly as the [ ] tag at the start of its line (v01, v02 …). "
                         "Everyone is a fictional ordinary person (not a celebrity, resembles no real person). "
                         f"{'Horizontal 16:9' if fmt == 'longform' else 'Vertical 9:16'}, {ai.video_seconds_for()} seconds each, close-up on the speaker's face, bright, ABSOLUTELY NO TEXT or subtitles. "
                         "LANGUAGE: JAPANESE ONLY. Every spoken word in every clip is natural, fluent Japanese (standard Tokyo accent). Do NOT speak Korean. Do NOT translate the lines.",
                         *( [f"CHARACTER / SETTING / VOICE LOCK (identical in every clip): {lock_ctx(data, video=True)}"] if lock_ctx(data, video=True) else [] ), ""]
        only_missing = st.checkbox("그림이 아직 없는 컷만 문구에 넣기 (늘린 새 장면만 만들 때)",
                                   value=any(c.get("new") for c in data["cuts"]), key="flow_only_missing")
        # 새 프로젝트(아직 그림 없음)는 그림 번호를 c01, c02, c03 … 차례대로 매김 (플로우가 번호를 당겨 붙여도 맞게)
        if not data.get("naming") and not any(x for x in (p / "재료").glob("*") if x.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and "기준" not in x.name):
            data["naming"] = "seq"; save_script(p, data)
        seqm = data.get("naming") == "seq"
        if seqm:
            lines_all[0] = "아래 그림들을 순서대로 만들어 줘. 각 그림의 이름(제목)은 줄 맨 앞 [ ] 안의 이름 그대로 지어 줘 (c01, c02, c03 … 차례대로)."
        for c in data["cuts"]:
            if only_missing and cut_file(p, int(c["no"])):
                continue
            if c["kind"] == "video" and str(data.get('channel', '')).startswith('oneuli') and fmt != "longform":   # 오늘이 1인 쇼츠: 짧은 문구
                vid_lines.append(f"[{vtag(data, c['no'])}] " + ai.solo_flow(c, seconds=ai.video_seconds_for(), ja=ai.is_ja(c.get("line"))).replace("\n", " / "))
            elif c["kind"] == "video" and ai.is_ja(c.get("line")):   # 일본어 대사는 영어 문구로 (한국어 문구면 한국어로 말해 버림)
                vid_lines.append(f"[{vtag(data, c['no'])}] " + ai.flow_video_ja(c, data.get("characters", ""), solo=str(data.get('channel','')).startswith('oneuli'),
                                                                               ratio="horizontal 16:9" if fmt == "longform" else "vertical 9:16").replace("\n", " / "))
            elif c["kind"] == "video":
                vid_lines.append(f"[{vtag(data, c['no'])}] {ai.video_seconds_for()}초 영상, {c.get('speaker_en') or c.get('speaker','')} 말함: \"{c['line']}\""
                                 + (f" → 이어서 {c.get('speaker2_en') or c.get('speaker2','상대')} 대답: \"{c['line2']}\"" if (c.get('line2') or '').strip() else "")
                                 + (" / 대사는 따옴표 안 일본어 그대로, 자연스러운 일본어 발음으로 말함" if ai.is_ja(c.get("line")) else "")
                                 + " / 듣는 상대는 카메라 앞 어깨 너머로, 말하는 사람은 상대를 마주 보며 / 또박또박 또렷한 발음, 보통 빠르기, 말 겹침·배경음악 없이 / 인물 옷·머리·얼굴은 고정표 그대로" + f" / 장면: {c['visual']} / {ai.acting(c, solo=str(data.get('channel','')).startswith('oneuli'))}" + " / 글자·자막 절대 넣지 말 것")
            else:
                tagf = (lambda sl_: f"c{seq_no(data, sl_):02d}") if seqm else (lambda sl_: f"c{int(str(sl_).split('-')[0]):02d}" + (f"-{str(sl_).split('-')[1]}" if "-" in str(sl_) else ""))
                lines_all.append(f"[{tagf(int(c['no']))}] 장면(일렬 전신 금지): {c['visual']} (인물 옷·머리는 고정표 그대로)")
                for k_, v_ in enumerate(c.get("shots") or [], 2):
                    sk_ = f"{int(c['no'])}-{k_}"
                    lines_all.append(f"[{tagf(sk_)}] 장면(일렬 전신 금지): {v_}")
        lines_all = [soften(x) for x in lines_all]
        head_ = [x for x in lines_all if not x.startswith("[")]
        body_ = [x for x in lines_all if x.startswith("[")]
        if lock_ctx(data):
            head_.insert(2, "【고정 배경·물건 — 모든 그림에 똑같이】 " + lock_ctx(data))
        head_.insert(2, "【같은 이야기·같은 인물】 모든 그림은 한 이야기의 장면이에요. 줄에 따로 적혀 있지 않으면 시대·장소는 이야기 배경 그대로(현대 이야기에 한복·옛날 부엌 금지), "
                        "인물은 위 등장인물의 얼굴·머리·옷 색 그대로 — 처음 보는 새 얼굴 금지. 간판·글자·로고 금지. 한 장에 한 장면(두 칸으로 나뉜 그림 금지).")
        CH_ = 20
        groups_ = [body_[i:i + CH_] for i in range(0, len(body_), CH_)] or [[]]
        if len(groups_) == 1:
            st.text_area("① 그림 전체 문구 (그림 번호 c01, c02 … 차례대로) — 복사해서 플로우 채팅창에 한 번에" if seqm else "① 그림 전체 문구 (그림 컷만 — 2, 2-2, 2-3, 4 … 순서) — 복사해서 플로우 채팅창에 한 번에",
                         "\n".join(head_ + groups_[0]), height=220, key=f"flow_all_{abs(hash(chr(10).join(groups_[0]))) % 10**8}")
        else:
            st.info(f"그림이 {len(body_)}장이라 {len(groups_)}묶음으로 나눴어요(한 번에 20장까지). 플로우는 한 번에 24장까지 되지만 넘치면 인물·시대를 잊고 뒤죽박죽 그려요. "
                    "**묶음마다 플로우 새 채팅창**을 열고, 인물 기준 그림을 첨부한 뒤 붙여 넣으세요. (묶음마다 규칙·인물 설명이 다시 들어 있어요)")
            for gi_, g_ in enumerate(groups_, 1):
                st.text_area(f"① 그림 문구 {gi_}/{len(groups_)}묶음 ({g_[0].split(']')[0][1:]} ~ {g_[-1].split(']')[0][1:]})",
                             "\n".join(head_ + g_), height=180, key=f"flow_all_{gi_}_{abs(hash(chr(10).join(g_))) % 10**8}")
        if len(vid_lines) > 2:
            st.text_area("②-1 대사 영상 문구 한 번에 — ①의 그림이 다 나온 뒤, 같은 채팅창에 이어서 붙여 넣기",
                         "\n".join(soften(x) for x in vid_lines), height=150, key=f"flow_vids_{abs(hash(chr(10).join(vid_lines))) % 10**8}")
        empty = [int(c["no"]) for c in data["cuts"] if not cut_file(p, int(c["no"]))]
        with st.expander("📂 받은 순서대로 넣기 (가장 정확) — 다운로드 폴더에서 '받은 시간 순서'로 바로 가져오기", expanded=True):
            st.caption("플로우에서 그림을 1번부터 차례로 받았다면, 받은 시간 순서 = 컷 순서예요. "
                       "파일 이름이 뒤죽박죽이어도 상관없어요.")
            imp_dir = st.text_input("그림을 받은 폴더 (주소창에서 복사해 붙여 넣기)", cfg.get("import_dir", str(Path.home() / "Downloads")),
                                    key="imp_dir")
            ic1, ic2, ic3 = st.columns(3)
            mins = ic1.number_input("최근 몇 분 안에 받은 것", 5, 1440, 120, step=10)
            rev = ic2.checkbox("거꾸로 (최신 → 오래된 순)", value=False)
            dd2 = ic3.checkbox("비슷한 그림 2장이면 한 장만", value=True)
            folder = Path(imp_dir.strip().strip('"'))
            if folder.is_dir():
                import time as _t
                now_ = _t.time()
                files_ = [f for f in folder.iterdir() if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                          and now_ - f.stat().st_mtime <= mins * 60 and "기준" not in f.name]
                files_.sort(key=lambda f: f.stat().st_mtime, reverse=rev)
                if dd2 and len(files_) > 1:
                    kept = []
                    for f in files_:
                        sg = _img_sig(f.name, f.stat().st_size, f.read_bytes())
                        if not any(_similar(sg, k_[1]) for k_ in kept):
                            kept.append((f, sg))
                    files_ = [k_[0] for k_ in kept]
                slots_ = []
                for c in data["cuts"]:
                    if c["kind"] != "image":
                        continue
                    n_ = int(c["no"])
                    slots_.append(str(n_))
                    slots_ += [f"{n_}-{k_}" for k_ in range(2, 2 + len(c.get("shots") or []))]
                st.write(f"그림 **{len(files_)}장** 찾음 → 그림 자리 **{len(slots_)}곳** (2, 2-2, 2-3, 4 … 순서)")
                if files_:
                    pv = st.columns(8)
                    for i_, (f, sl) in enumerate(list(zip(files_, slots_))[:16]):
                        try:
                            pv[i_ % 8].image(_small(str(f), f.stat().st_mtime, 160), caption=sl, width="stretch")
                        except Exception:
                            pass
                    if len(files_) != len(slots_):
                        st.warning("그림 수와 자리 수가 달라요. 받은 그림이 빠졌거나 더 있는지 확인하세요 (남는 쪽은 안 넣어요).")
                    by_name = {}
                    for f in files_:        # 같은 자리 2장이면 먼저 받은 것만
                        sl_ = slot_of(f.name, data)
                        if sl_ is not None and str(sl_) not in by_name:
                            by_name[str(sl_)] = f
                    if by_name:
                        st.info(f"파일 이름(c02, c02-2 …)으로 {len(by_name)}장의 자리를 찾았어요 → 이름대로 넣어요.")
                    if st.button("📥 그림 자리에 넣기 (이름이 있으면 이름대로, 없으면 받은 순서대로)", type="primary"):
                        pairs_ = list(by_name.items()) if by_name else list(zip(slots_, files_))
                        pairs_ = [(f, sl) for sl, f in pairs_] if by_name else [(f, sl) for sl, f in pairs_]
                        for f, sl in pairs_:
                            vids_ = {int(c["no"]) for c in data["cuts"] if c["kind"] == "video"}
                            if "-" in sl:
                                n_, sub_ = sl.split("-")
                                if int(sub_) not in (2, 3):
                                    continue
                                stem = f"{int(n_):02d}_{EXTRA[int(sub_) - 2]}"
                            elif int(sl) in vids_:
                                stem = f"{int(sl):02d}_첫장면"      # 대사 영상 컷의 그림 = 첫 장면 그림
                            else:
                                stem = f"{int(sl):02d}"
                            for old in (p / "재료").glob(f"{stem}.*"):
                                old.unlink()
                            (p / "재료" / f"{stem}{'.png' if stem.endswith('_첫장면') else f.suffix.lower()}").write_bytes(f.read_bytes())
                        cfg["import_dir"] = str(folder); config.save(cfg)
                        st.success(f"{min(len(files_), len(slots_))}장을 받은 순서대로 넣었어요.")
                        st.rerun()
            else:
                st.caption("폴더를 찾을 수 없어요. 파일 탐색기 주소창을 눌러 주소를 복사해 붙여 넣으세요.")
        ups = st.file_uploader("② 플로우에서 받은 파일들을 한꺼번에 올리기 — 올린 뒤 그림을 보고 컷 번호만 골라 주세요",
                               type=["png", "jpg", "jpeg", "webp", "mp4", "mov"],
                               accept_multiple_files=True, key="bulk_up")
        dedup = st.checkbox("같은 장면이 2장씩 나왔으면 한 장만 쓰기 (비슷한 그림은 자동으로 빼기)", value=True, key="dedup")
        if ups:
            def _save(u, no):
                if isinstance(no, str) and no.endswith("-시작"):   # 대사 컷의 시작 그림
                    stem = f"{int(no.split('-')[0]):02d}_첫장면"
                elif isinstance(no, str) and "-" in no:      # 그림 컷의 2·3번째 화면
                    n_, sub_ = no.split("-")
                    stem = f"{int(n_):02d}_{EXTRA[int(sub_) - 2]}"
                else:
                    stem = f"{int(no):02d}"
                for old in (p / "재료").glob(f"{stem}.*"):
                    old.unlink()
                ext = ".png" if stem.endswith("_첫장면") else Path(u.name).suffix.lower()
                (p / "재료" / f"{stem}{ext}").write_bytes(u.getbuffer())

            sig = p.name + "|" + "|".join(f"{u.name}:{u.size}" for u in ups)
            if st.session_state.get("_bulk_sig") != sig:
                # 새로 올린 묶음 → 빈 자리에 순서대로 '바로' 넣기 (그림: 2 → 2-2 → 2-3 → 4 …, 영상: 1 → 3 …)
                vid_slots = [int(c["no"]) for c in data["cuts"] if c["kind"] == "video" and not cut_file(p, int(c["no"]))]
                img_slots = []
                for c in data["cuts"]:
                    n_ = int(c["no"])
                    if c["kind"] == "video":
                        continue      # 대사 영상 자리(1·3·5…)에는 그림을 자동으로 넣지 않음
                    if not cut_file(p, n_):
                        img_slots.append(n_)
                    have_x = [x.stem.split("_")[1] for x in extra_files(p, n_)]
                    for k_, t_ in list(enumerate(EXTRA, 2))[:len(c.get("shots") or [])]:   # 대본에 추가 화면이 있을 때만
                        if t_ not in have_x:
                            img_slots.append(f"{n_}-{k_}")
                plan0, vi, ii = [], 0, 0
                for u in ups:
                    if Path(u.name).suffix.lower() in (".mp4", ".mov"):
                        plan0.append(vid_slots[vi] if vi < len(vid_slots) else "넣지 않음"); vi += 1
                    else:
                        plan0.append(img_slots[ii] if ii < len(img_slots) else "넣지 않음"); ii += 1
                # ① 파일 이름에 자리(c02, c02-2, v01)가 있으면 그대로 — 가장 정확
                named, dup_ = 0, 0
                vid_nos_ = {int(c["no"]) for c in data["cuts"] if c["kind"] == "video"}
                seen_ = set()
                for k, u in enumerate(ups):
                    sl = slot_of(u.name, data)
                    if sl is None:
                        continue
                    is_img_ = Path(u.name).suffix.lower() not in (".mp4", ".mov")
                    if is_img_ and isinstance(sl, int) and sl in vid_nos_:
                        sl = f"{sl}-시작"          # 대사 영상 컷의 그림 = 영상 만들 첫 장면 그림
                    if (sl, is_img_) in seen_:      # 같은 자리 그림이 2장(플로우가 2장씩 만든 것) → 먼저 받은 것만
                        plan0[k] = "넣지 않음"; dup_ += 1
                        continue
                    seen_.add((sl, is_img_)); plan0[k] = sl; named += 1
                if named:
                    st.info(f"파일 이름으로 {named}개 자리를 찾았어요." + (f" 같은 자리에 2장 이상인 {dup_}장은 빼 두었어요(아래 목록에서 바꿀 수 있어요)." if dup_ else ""))
                # ② 이름이 없는 그림만 AI가 보고 맞추기
                pic_idx = [k for k, u in enumerate(ups) if Path(u.name).suffix.lower() not in (".mp4", ".mov")
                           and slot_of(u.name, data) is None]
                if dedup and len(pic_idx) > 1:
                    # 비슷한 그림(같은 문구로 2장 나온 것) 찾기 → 한 장만 남김
                    keep, dropped = [], 0
                    sigs = {k: _img_sig(ups[k].name, ups[k].size, ups[k].getvalue()) for k in pic_idx}
                    for k in pic_idx:
                        if any(_similar(sigs[k], sigs[j]) for j in keep):
                            plan0[k] = "넣지 않음"; dropped += 1
                        else:
                            keep.append(k)
                    pic_idx = keep
                    if dropped:
                        st.info(f"비슷한 그림 {dropped}장을 빼고 {len(keep)}장으로 자리를 맞췄어요. (빠진 그림은 아래 목록에서 '넣지 않음'으로 보여요)")
                if pic_idx and img_slots and cfg.get("anthropic_api_key"):
                    desc = {}
                    for c in data["cuts"]:
                        if c["kind"] != "image":
                            continue
                        n_ = int(c["no"])
                        allv = [c.get("visual", "")] + list(c.get("shots") or [])
                        for k_, v_ in enumerate(allv, 1):
                            key_ = str(n_) if k_ == 1 else f"{n_}-{k_}"
                            if (n_ if k_ == 1 else key_) in img_slots:
                                desc[key_] = v_
                    try:
                        # 20장씩 나눠서 맞추기 (한 번에 너무 많으면 AI가 못 받음) — 이미 찬 자리는 다음 묶음에서 뺌
                        remaining = dict(desc)
                        bar = st.progress(0.0, text="AI가 그림을 보고 맞는 자리를 찾는 중…")
                        fails = 0
                        for b0 in range(0, len(pic_idx), 12):
                            chunk = pic_idx[b0:b0 + 12]
                            if not remaining:
                                for k in chunk:
                                    plan0[k] = "넣지 않음"
                                continue
                            try:
                                got = ai.match_images(cfg, remaining, [ups[k].getvalue() for k in chunk])
                            except Exception:
                                fails += 1
                                continue      # 이 묶음만 순서대로 둠
                            for k, g in zip(chunk, got):
                                plan0[k] = int(g) if g.isdigit() else g
                                remaining.pop(g, None)
                            bar.progress(min(1.0, (b0 + len(chunk)) / len(pic_idx)),
                                         text=f"AI 자리 맞추기 {min(b0 + len(chunk), len(pic_idx))}/{len(pic_idx)}")
                        if fails:
                            st.warning(f"AI 자리 맞추기 중 {fails}묶음은 못 해서 그 부분만 올린 순서대로 넣었어요. 아래 '🤖 다시 맞추기'를 눌러 보세요.")
                    except Exception as e:
                        st.warning(f"AI 자리 맞추기를 못 해서 올린 순서대로 넣었어요 ({str(e)[:80]}). 아래 '🤖 다시 맞추기'를 눌러 보세요.")
                for u, no in zip(ups, plan0):
                    if no != "넣지 않음":
                        _save(u, no)
                st.session_state["_bulk_sig"] = sig
                st.session_state["_bulk_plan"] = plan0
                st.success(f"{sum(1 for x in plan0 if x != '넣지 않음')}개 파일을 빈 자리에 바로 넣었어요. "
                           "순서가 틀린 게 있으면 아래에서 번호를 바꾸고 '다시 넣기'를 누르세요.")
            plan0 = st.session_state.get("_bulk_plan", [])
            all_nos = ["넣지 않음"]
            for c in data["cuts"]:
                all_nos.append(int(c["no"]))
                if c["kind"] == "image":
                    all_nos += [f"{int(c['no'])}-2", f"{int(c['no'])}-3"]
                else:
                    all_nos.append(f"{int(c['no'])}-시작")
            plan = {}
            # ---- 👆 눌러서 넣기: 자리 설명을 보면서 맞는 그림을 차례로 누르기 (가장 확실) ----
            with st.expander("👆 눌러서 넣기 — 위에 나온 '지금 자리' 설명을 보고 맞는 그림을 누르면 차례로 들어가요", expanded=False):
                order_ = []
                for c in data["cuts"]:
                    if c["kind"] != "image":
                        continue
                    n_ = int(c["no"])
                    allv = [c.get("visual", "")] + list(c.get("shots") or [])
                    for k_, v_ in enumerate(allv, 1):
                        order_.append((str(n_) if k_ == 1 else f"{n_}-{k_}", v_, c.get("narration", "")))
                pos = st.session_state.get("_click_pos", 0)
                used_ = set(st.session_state.get("_click_used", []))
                if pos >= len(order_):
                    st.success("모든 그림 자리를 채웠어요! 🎉")
                    if st.button("처음부터 다시", key="click_reset"):
                        st.session_state["_click_pos"] = 0; st.session_state["_click_used"] = []; st.rerun()
                else:
                    sl, vis, nar = order_[pos]
                    _sn = seq_no(data, sl) if data.get("naming") == "seq" else None
                    st.markdown(f"### 지금 자리: **{('c%02d · 컷 ' % _sn) if _sn else ''}{sl}** ({pos + 1}/{len(order_)})")
                    st.caption(f"나레이션: {nar[:120]}…")
                    st.caption(f"장면: {vis[:200]}")
                    b1, b2 = st.columns(2)
                    if b1.button("⏭ 이 자리 건너뛰기", key="click_skip"):
                        st.session_state["_click_pos"] = pos + 1; st.rerun()
                    if b2.button("⏮ 한 칸 뒤로", key="click_back", disabled=pos == 0):
                        st.session_state["_click_pos"] = max(0, pos - 1); st.rerun()
                    gc = st.columns(8)
                    shown = 0
                    for k, u in enumerate(ups):
                        if Path(u.name).suffix.lower() in (".mp4", ".mov") or u.name in used_:
                            continue
                        box = gc[shown % 8]; shown += 1
                        try:
                            box.image(_upload_thumb(u.name, u.size, u.getvalue()), width="stretch")
                        except Exception:
                            box.write(u.name[:12])
                        if box.button("여기 넣기", key=f"click_{k}_{u.name}"):
                            _save(u, int(sl) if sl.isdigit() else sl)
                            st.session_state["_click_used"] = list(used_ | {u.name})
                            st.session_state["_click_pos"] = pos + 1
                            st.rerun()
            vids_set_ = {int(c["no"]) for c in data["cuts"] if c["kind"] == "video"}
            def slot_label(x):
                if x == "넣지 않음":
                    return "넣지 않음"
                if isinstance(x, str) and x.endswith("-시작"):
                    return f"{vtag(data, x.split('-')[0])} 첫 장면 그림"
                if isinstance(x, int) and x in vids_set_:
                    return f"{vtag(data, x)} 대사 영상"
                n_ = seq_no(data, x) if data.get("naming") == "seq" else None
                return f"c{n_:02d}  (컷 {x})" if n_ else f"컷 {x}"
            def _ord(k):      # 그림 번호 순서대로 보여 주기
                x = plan0[k] if k < len(plan0) else "넣지 않음"
                if x == "넣지 않음":
                    return (2, 0)
                n_ = seq_no(data, x)
                return (0, n_) if n_ else (1, int(str(x).split("-")[0]))
            grid = st.expander(f"올린 파일 {len(ups)}개와 들어간 자리 보기·바꾸기 (그림 번호 순서)", expanded=True)
            cols = grid.columns(8)
            for i_, k in enumerate(sorted(range(len(ups)), key=_ord)):
                u = ups[k]
                box = cols[i_ % len(cols)]
                if Path(u.name).suffix.lower() in (".mp4", ".mov"):
                    box.markdown(f"🎬 **영상**  \n{u.name[:18]}")
                else:
                    try:
                        box.image(_upload_thumb(u.name, u.size, u.getvalue()), width="stretch")
                    except Exception:
                        box.write(u.name[:18])
                g = plan0[k] if k < len(plan0) and plan0[k] in all_nos else "넣지 않음"
                plan[k] = box.selectbox("컷", all_nos, index=all_nos.index(g), key=f"assign_{k}_{u.name}",
                                        label_visibility="collapsed", format_func=slot_label)
            if st.button("🤖 AI로 처음부터 다시 맞추기 (이번에 올린 파일이 들어간 자리를 비우고 다시)"):
                for no in st.session_state.get("_bulk_plan", []):
                    if no == "넣지 않음":
                        continue
                    if isinstance(no, str) and no.endswith("-시작"):
                        stem = f"{int(no.split('-')[0]):02d}_첫장면"
                    elif isinstance(no, str) and "-" in no:
                        n_, sub_ = no.split("-"); stem = f"{int(n_):02d}_{EXTRA[int(sub_) - 2]}"
                    else:
                        stem = f"{int(no):02d}"
                    for old in (p / "재료").glob(f"{stem}.*"):
                        old.unlink()
                st.session_state["_bulk_sig"] = None
                st.rerun()
            if st.button("📥 바꾼 번호로 다시 넣기"):
                for k, u in enumerate(ups):
                    if plan[k] != "넣지 않음":
                        _save(u, plan[k])
                st.session_state["_bulk_plan"] = [plan[k] for k in range(len(ups))]
                st.success("바꾼 번호로 다시 넣었어요.")
        st.divider()
        for c in data["cuts"]:
            no = int(c["no"])
            f = cut_file(p, no)
            l, m, r = st.columns([2, 3, 2])
            l.markdown(f"### 컷 {no} · {'🎥 대사 영상' if c['kind']=='video' else '🖼️ 이미지+나레이션'}")
            if c["kind"] == "image" and data.get("naming") == "seq":
                nums_ = [seq_no(data, no)] + [seq_no(data, f"{no}-{k_}") for k_ in range(2, 2 + len(c.get("shots") or []))]
                l.markdown("**🔢 그림 번호:** " + " · ".join(f"`c{n_:02d}`" for n_ in nums_ if n_))
            elif c["kind"] == "video":
                l.markdown(f"**🔢 영상 번호:** `{vtag(data, no)}`")
            if c.get("chapter"):
                l.markdown(f"**📖 {c['chapter']}**")
            l.write(ai.sub_text(c).replace("\n", "  \n") if c["kind"] == "video" else c.get("narration", ""))
            _ko = (" / ".join(x for x in [c.get("line_ko"), c.get("line2_ko")] if x) if c["kind"] == "video" else c.get("narration_ko"))
            if _ko:
                l.caption(f"🇰🇷 뜻: {_ko}")
            if c["kind"] == "video":   # 대사(자막) 바로 고치기 — 플로우 문구·완성 영상 자막에 함께 반영
                _new = l.text_area("✏️ 대사(자막) 고치기", c.get("line", ""), height=90, key=f"edl_{p.name}_{no}")
                if l.button("💾 이 대사 저장", key=f"edls_{p.name}_{no}") and _new.strip() != (c.get("line") or "").strip():
                    if ai.is_ja(_new) and not ai.is_ja(c.get("line")) and not c.get("line_ko"):
                        c["line_ko"] = c.get("line", "")   # 한국어 → 일본어로 바꾸면 한국어는 '뜻'으로 남김
                    c["line"] = _new.strip()
                    save_script(p, data)
                    st.rerun()
            solo_ = str(data.get('channel', '')).startswith('oneuli') and fmt != "longform"
            if c["kind"] == "video" and solo_:   # 오늘이 1인 쇼츠: 기준 그림이 다 담고 있으니 아주 짧게 (정책 거절 줄이기)
                flow = ai.solo_flow(c, seconds=ai.video_seconds_for(c.get('line')), ja=ai.is_ja(c.get("line")), ratio="vertical 9:16")
            elif c["kind"] == "video":
                # 플로우 영상은 짧게 — 시작 그림이 인물·배경을 이미 담고 있음 (긴 문구는 거절되기 쉬움)
                if ai.is_ja(c.get("line")):   # 일본어 대사: 한국어 문구면 플로우가 한국어로 말해 버려서 영어 문구로
                    flow = ai.flow_video_ja(c, data.get("characters", ""), solo=str(data.get('channel','')).startswith('oneuli'),
                                            seconds=ai.video_seconds_for(c.get('line')), ratio="horizontal 16:9" if fmt == "longform" else "vertical 9:16")
                else:
                  flow = (f"첨부한 시작 그림에서 이어지는 {ratio_ko} {ai.video_seconds_for(c.get('line'))}초 영상. {c['visual']}\n"
                        + (f"인물 고정표(옷 색·머리 모양·얼굴 그대로, 절대 바꾸지 말 것): {data['cast']}. " if (data.get('cast') or '').strip() else "인물은 기준 그림과 똑같이(옷 색·머리 모양·얼굴 그대로). ") + "\n"
                        f"{ai.dialog_ko(c)}\n"
                        + ("두 사람만 차례로 말하고(동시에 말하지 않음) 다른 사람은 말하지 않음. 어깨 너머 투샷으로 두 얼굴이 가깝고 또렷하게. "
                           if (c.get('line2') or '').strip() else
                           "다른 사람은 말하지 않음. 대화하는 두 사람은 서로 마주 보는 자리 — 듣는 사람은 카메라 바로 앞에 어깨·뒷머리만 크게 걸쳐 보이고(오버 더 숄더), 말하는 사람은 그 사람을 정면으로 보며 말함. 듣는 사람이 말하는 사람 뒤쪽에 서 있으면 안 됨. 말하는 사람 얼굴은 아주 가깝게(눈동자까지 또렷). ") +
                        ("말은 빠르고 경쾌하게, 말끝(~요)을 늘이지 말고 짧게 딱 끊어서. " if "brisk pace" in c.get("visual", "") else "") +
                        "표정은 눈썹·눈빛·입꼬리까지 세밀하게 바뀌고, 손짓·몸짓은 크게. 또박또박 또렷한 한국어 발음, 말 빠르기는 보통(빨리 몰아치지 않음), 두 사람 말이 겹치지 않게 한 사람씩, 배경음악·효과음 없이 조용한 방. " + ai.acting(c, solo=str(data.get('channel','')).startswith('oneuli')) + " "
                        f"시작 그림과 같은 그림체({art_style(cfg)[1].split('(')[0]}), 밝고 환한 분위기, 자막 없이.")
            else:
                _t = (lambda sl_: f"c{seq_no(data, sl_):02d}") if data.get("naming") == "seq" else (lambda sl_: f"컷 {sl_} 장면")
                flow = (f"[{_t(no)}] {c['visual']}"
                        + "".join(f"\n[{_t(f'{no}-{k_}')}] {v_}" for k_, v_ in enumerate(c.get("shots") or [], 2))
                        + "\n[인물] " + (f"인물 고정표(옷 색·머리 모양·얼굴 그대로, 절대 바꾸지 말 것): {data['cast']}. " if (data.get('cast') or '').strip() else "인물은 기준 그림과 똑같이(옷 색·머리 모양·얼굴 그대로). ")
                        + f"\n[공통] {ratio_ko}, {art_style(cfg)[1]}, 화면은 밝게(햇살·환한 조명), 배경·건물·옷은 이야기 시대와 장소 그대로 "
                        "(더 부유하거나 현대식으로 바꾸지 말 것), 각 그림은 그 나레이션 순간의 동작·물건·표정 그대로, 눈은 항상 뜨고 감정이 보이게(눈 감은 얼굴·무표정 금지), 화면 비율에 꽉 차게(위아래·양옆 빈 띠 없이), 뒤는 흐리고 이름 없는 다른 사람 없이, 정지 그림은 열쇠 물건 클로즈업이나 인물 얼굴 클로즈업(멀리서 형체만 보이는 장면 금지), 인물은 옛날 이야기라도 단정하고 깔끔하게, 얼굴은 아주 가깝게(얼굴이 화면을 거의 채우고 눈동자까지 또렷하게 보여 감정이 읽히게), 두 사람이 대화하는 장면이면 서로 마주 보게 — 상대는 카메라 바로 앞에 어깨·뒷머리만 걸쳐 보이고(오버 더 숄더) 주인공 얼굴을 크게(상대가 주인공 뒤쪽에 서 있으면 안 됨), 주변은 흐리고 단순하게(지저분한 물건 없이), 한 장에 한 장면만(여러 칸·분할 화면·콜라주 금지), 글자·자막 없이. 평범한 일반인 얼굴(화장 옅게, 자연스러운 피부). "
                        + f"등장인물: {data.get('characters','')}")
            flow = soften(flow)
            m.text_area("플로우에 넣을 문구 (복사) — 맨 위가 이 컷만의 장면", flow, height=170, key=f"flow{no}_{abs(hash(flow)) % 10**8}")
            up = m.file_uploader("플로우에서 받은 파일 올리기", type=["png", "jpg", "jpeg", "webp", "mp4", "mov"], key=f"up{no}")
            if new_upload(f"{p.name}_{no}", up):
                for old in (p / "재료").glob(f"{no:02d}.*"):
                    if not safe_unlink(m, old):
                        st.session_state.pop(f"_up_{p.name}_{no}", None)
                ext = Path(up.name).suffix.lower()
                (p / "재료" / f"{no:02d}{ext}").write_bytes(up.getbuffer())
                f = cut_file(p, no)
            if f:
                if f.suffix.lower() in (".mp4", ".mov"):
                    r.success(f"🎬 영상 있음 ({f.name})")
                    if r.checkbox("▶ 재생해 보기", key=f"play{no}"):
                        r.video(f.read_bytes())
                else:
                    show_small(r, f)
                # 잘못 들어간 재료: 지우기 / 다른 컷으로 옮기기 (대사 컷·그림 컷 모두)
                if c["kind"] != "image" and r.button(f"🗑 컷 {no} 영상 지우기", key=f"delv{no}"):
                    if safe_unlink(r, f):
                        st.session_state.pop(f"_up_{p.name}_{no}", None); st.rerun()
                _others = [int(x["no"]) for x in data["cuts"] if int(x["no"]) != no]
                mv1, mv2 = r.columns([2, 1])
                _to = mv1.selectbox("잘못 들어갔으면 → 옮길 컷", ["옮기지 않음"] + _others, key=f"mvto{no}", label_visibility="collapsed")
                if _to != "옮기지 않음" and mv2.button("옮기기", key=f"mvgo{no}"):
                    ok_ = True
                    for old_ in (p / "재료").glob(f"{int(_to):02d}.*"):
                        ok_ = ok_ and safe_unlink(r, old_)
                    if ok_:
                        try:
                            f.rename(p / "재료" / f"{int(_to):02d}{f.suffix.lower()}")
                            st.session_state.pop(f"_up_{p.name}_{no}", None); st.session_state.pop(f"_up_{p.name}_{_to}", None)
                            st.rerun()
                        except Exception as e_:
                            r.error(f"옮기지 못했어요: {e_}")
            if c["kind"] == "image":
                ex = extra_files(p, no)
                r.caption(f"추가 화면 {len(ex)}/2장 (있으면 5~6초마다 번갈아 보여 줘요)")
                for e_ in ex:
                    show_small(r, e_)
                    if r.button(f"🗑 {e_.stem} 지우기", key=f"delx_{e_.stem}"):
                        if safe_unlink(r, e_): st.rerun()
                if f and r.button(f"🗑 컷 {no} 재료 지우기", key=f"del{no}"):
                    if safe_unlink(r, f):
                        st.session_state.pop(f"_up_{p.name}_{no}", None); st.rerun()
            else:
                still = p / "재료" / f"{no:02d}_첫장면.png"
                if c["kind"] == "video" and still.exists():
                    show_small(r, still, caption="첫 장면 그림 (플로우 시작 이미지)")
                    r.download_button("⬇ 첫 장면 그림 받기", still.read_bytes(), file_name=f"컷{no}_첫장면.png",
                                      mime="image/png", key=f"dl{no}")
                    r.warning("대사 영상을 플로우에서 만들어 올려 주세요")
                    if r.button(f"🗑 컷 {no} 첫 장면 그림 지우기", key=f"delst{no}"):
                        still.unlink(); st.rerun()
                else:
                    r.warning("아직 재료 없음")
        if st.button("📂 재료 폴더 열기"):
            open_folder(p / "재료")

# ================= ③ 완성 영상 =================
if page == "③ 완성 영상":
    ps = projects()
    if not ps:
        st.info("먼저 ① 탭에서 대본을 저장하세요.")
    else:
        p = st.selectbox("프로젝트", ps, format_func=lambda x: x.name, key="p3")
        data = load_script(p)
        fmt = data.get("format", "shorts")
        aspect = "16:9" if fmt == "longform" else "9:16"
        ratio_ko = "가로 16:9" if fmt == "longform" else "세로 9:16"
        missing = [int(c["no"]) for c in data["cuts"] if not cut_file(p, int(c["no"]))]
        if missing:
            st.warning(f"재료가 없는 컷: {missing} — ② 탭에서 채워 주세요.")
        with st.expander("🎨 썸네일 전용 그림 (영상 장면 말고, 주인공 중심·밝게)", expanded=True):
            sp_ = p / "재료" / "썸네일전용.png"
            u1, u2 = st.columns([3, 2])
            u1.caption("영상 장면을 쓰지 않고 썸네일만을 위한 그림을 따로 만들어요. "
                       "인물 기준 그림이 있으면 같은 얼굴로 그려요.")
            if u1.button("🎨 썸네일 그림 만들기 (1장, 수십 원)", key="mk_thimg"):
                try:
                    with st.spinner("썸네일 그림 만드는 중…"):
                        make_thumb_image(p, data, fmt); make_thumbs(p, data, fmt)
                    st.success("썸네일 그림과 썸네일 A·B를 새로 만들었어요.")
                except Exception as e:
                    st.error(f"오류: {e}")
            u1.text_area("또는 플로우에 넣을 문구 (무료)",
                         "썸네일용 사진. 주인공 가슴 위까지 가깝게, 얼굴을 아주 크게(이마부터 턱까지 화면 높이의 절반, 눈동자까지 또렷하게), 얼굴은 가로 가운데(가장자리에 잘리지 않게), 다른 인물은 뒤에 작고 흐리게, " +
                         ("얼굴은 화면 위쪽, 아래쪽은 단순하게 비워 두기. " if fmt != "longform" else "얼굴은 오른쪽, 왼쪽과 아래는 단순하게. ") +
                         "놀람·눈물·분노처럼 감정이 크게 드러나는 표정, 아주 밝은 조명, 배경은 밝고 흐리게, 글자 없이. "
                         f"{ratio_ko}. 등장인물: {data.get('characters','')}", height=110, key="th_flow")
            upt = u1.file_uploader("플로우에서 만든 썸네일 그림 올리기", type=["png", "jpg", "jpeg", "webp"], key="th_up")
            if new_upload(f"{p.name}_thimg", upt):
                for old_ in (p / "재료").glob("썸네일전용.*"):
                    old_.unlink()
                (p / "재료" / "썸네일전용.png").write_bytes(upt.getbuffer())
                make_thumbs(p, data, fmt)
                st.success("올린 그림으로 썸네일 A·B를 만들었어요.")
            if sp_.exists():
                show_small(u2, sp_, caption="썸네일 전용 그림")
                if u2.button("🗑 이 그림 빼기 (장면 그림으로 돌아가기)", key="del_thimg"):
                    sp_.unlink(); make_thumbs(p, data, fmt); st.rerun()
        with st.expander("🖼 썸네일 문구·장면 바꾸기 (영상은 그대로, 썸네일만 다시 만들어요 — 0원)", expanded=True):
            tl = (list(data.get("thumbnail", [])) + ["", ""])[:2]
            t1 = st.text_input("윗줄 (흰 글씨, 10자 안팎)", tl[0], key=f"th1_{p.name}")
            t2 = st.text_input("아랫줄 (노란 큰 글씨, 8자 안팎)", tl[1], key=f"th2_{p.name}")
            pics_ = scene_pics(p)
            names_ = [x.name for x in pics_]
            cur_ = [Path(x).name for x in data.get("thumb_scenes", [])]
            ca, cb = st.columns(2)
            def _pic_lbl(n_):
                st_ = Path(n_).stem
                if st_.endswith("_영상장면"):
                    return f"컷 {int(st_.split('_')[0])} 대사 영상 장면"
                if st_.endswith("_첫장면"):
                    return f"컷 {int(st_.split('_')[0])} 첫 장면 그림"
                return n_
            ia = ca.selectbox("썸네일 A 장면", names_, index=names_.index(cur_[0]) if cur_ and cur_[0] in names_ else 0,
                              key="tha", format_func=_pic_lbl) if names_ else None
            ib = cb.selectbox("썸네일 B 장면", names_, index=names_.index(cur_[1]) if len(cur_) > 1 and cur_[1] in names_ else min(1, len(names_) - 1),
                              key="thb", format_func=_pic_lbl) if names_ else None
            if ia:
                show_small(ca, p / "재료" / ia)
            if ib:
                show_small(cb, p / "재료" / ib)
            if st.button("🖼 이 문구·장면으로 썸네일 다시 만들기", key="remake_th"):
                data["thumbnail"] = [t1.strip(), t2.strip(), ""]
                save_script(p, data)
                try:
                    with st.spinner("썸네일 만드는 중…"):
                        make_thumbs(p, data, fmt, picks=[p / "재료" / ia, p / "재료" / ib] if ia and ib else None)
                    st.success("썸네일 A·B를 새로 만들었어요. 아래에서 확인하세요.")
                except Exception as e:
                    st.error(f"오류: {e}")
        with st.expander("✏️ 나레이션·자막 고치기 — 눌러서 펼치면 맨 아래에 '💾 고친 글 저장' 버튼 (고친 뒤 '영상 만들기'를 다시 누르면 반영돼요)"):
            st.caption("그림 컷: 나레이션 글을 고치면 목소리를 새로 만들어요(수십 원).  "
                       "대사 컷: 화면 자막만 바뀌어요 — 영상 속 실제 말소리는 영상을 다시 만들어야 바뀝니다.")
            edits = {}
            for c in data["cuts"]:
                no = int(c["no"])
                if c["kind"] == "image":
                    edits[no] = st.text_area(f"컷 {no} 나레이션", c.get("narration", ""), height=100, key=f"nar_{p.name}_{no}")
                else:
                    edits[no] = st.text_input(f"컷 {no} 대사 자막", c.get("line", ""), key=f"line_{p.name}_{no}")
                    if (c.get("line2") or "").strip():
                        edits[f"{no}b"] = st.text_input(f"컷 {no} 받아치는 대사 자막", c.get("line2", ""), key=f"line2_{p.name}_{no}")
            if st.button("💾 고친 글 저장", key="save_text"):
                changed = []
                for c in data["cuts"]:
                    no = int(c["no"])
                    field = "narration" if c["kind"] == "image" else "line"
                    if f"{no}b" in edits and edits[f"{no}b"] != c.get("line2", ""):
                        c["line2"] = edits[f"{no}b"]
                        changed.append(no)
                    if edits[no] != c.get(field, ""):
                        c[field] = edits[no]
                        changed.append(no)
                        if field == "narration":   # 옛 목소리 지우기 → 다음에 새로 만듦
                            for old in (p / "work").glob(f"*_{no:02d}.wav"):
                                old.unlink()
                save_script(p, data)
                st.success(f"저장했어요 (바뀐 컷: {changed or '없음'}). 아래 '🎬 영상 만들기'를 다시 누르세요.")
        mup = st.file_uploader("🎵 배경음악 파일 올리기 (mp3·wav·m4a — 한 번 올리면 music 폴더에 계속 남아요)",
                               type=["mp3", "wav", "m4a"], key="music_up")
        if mup is not None:
            dest = config.MUSIC / mup.name
            if not dest.exists():
                dest.write_bytes(mup.getbuffer())
                st.success(f"음악을 넣었어요: {mup.name} — 아래 목록에서 고르세요.")
        musics = [None] + sorted([m for m in config.MUSIC.iterdir() if m.suffix.lower() in (".mp3", ".wav", ".m4a")])
        music = st.selectbox("배경음악 (music 폴더의 곡)", musics, format_func=lambda m: "없음" if m is None else m.name)
        own_voice = st.checkbox("나레이션을 내가 녹음/다른 곳에서 만든 파일로 쓰기 (재료 폴더에 02_나레이션.mp3 처럼)")
        auto_thumb = st.checkbox("썸네일 전용 그림을 구글로 자동으로 만들기 (약 100원 — 끄면 플로우에서 만든 그림이나 장면 그림으로 무료)",
                                 value=False)
        n_voice = sum(1 for c in data["cuts"] if c["kind"] == "image" and c.get("narration")
                      and not (p / "work" / f"v_{cfg.get('tts_voice','Kore')}_{int(c['no']):02d}.wav").exists())
        st.caption(f"💰 이번에 드는 비용: 나레이션 목소리 {n_voice}개 (약 {n_voice * 5}~{n_voice * 15}원)"
                   + (" + 썸네일 그림 약 100원" if auto_thumb and not (p / "재료" / "썸네일전용.png").exists() else "")
                   + " — 이미 만든 목소리는 다시 만들지 않아요. 영상 편집 자체는 0원.")
        talk_speed = 1.0
        if any(c["kind"] == "video" for c in data["cuts"]):
            _def = float({c_["id"]: c_ for c_ in channels().values()}.get(data.get("channel"), {}).get("talk_speed", 1.0))
            _opts = [1.0, 1.1, 1.15, 1.2, 1.25, 1.3]
            talk_speed = st.select_slider("🗣 대사 영상 말 빠르기 (늘어지는 말끝을 빠르게 — 목소리 높낮이는 그대로)", options=_opts,
                                          value=_def if _def in _opts else 1.0, format_func=lambda v: "보통" if v == 1.0 else f"{v}배",
                                          key=f"talk_speed_{p.name}")
        if st.button("🎬 영상 만들기", type="primary", disabled=bool(missing), width="stretch"):
            log = Log()
            try:
                # 나레이션 목소리를 4개씩 동시에 미리 만들기
                from concurrent.futures import ThreadPoolExecutor, as_completed
                (p / "work").mkdir(exist_ok=True)
                tts_fail = []
                need = [c for c in data["cuts"] if c["kind"] == "image" and c.get("narration")
                        and not (own_voice and list((p / "재료").glob(f"{int(c['no']):02d}_나레이션.*")))
                        and not (p / "work" / f"v_{cfg.get('tts_voice','Kore')}_{int(c['no']):02d}.wav").exists()]
                if need:
                    log(f"나레이션 목소리 {len(need)}개를 하나씩 만드는 중… (한 개에 보통 10~40초, 길어도 2분 반이면 넘어가요)")
                    import concurrent.futures as _cf
                    pool = ThreadPoolExecutor(max_workers=len(need))
                    for k, c in enumerate(need, 1):
                        wav = p / "work" / f"v_{cfg.get('tts_voice','Kore')}_{int(c['no']):02d}.wav"
                        fu = pool.submit(ai.make_tts, cfg, c["narration"], wav)
                        try:
                            fu.result(timeout=150)
                            log(f"  ✔ 목소리 {c['no']} ({k}/{len(need)})")
                        except _cf.TimeoutError:
                            tts_fail.append(c["no"])
                            log(f"  ⚠ 컷 {c['no']} 목소리: 구글이 2분 반 넘게 대답이 없어 건너뛰어요 — 자막만 넣고 계속해요")
                        except Exception as e_:
                            tts_fail.append(c["no"])
                            log(f"  ⚠ 컷 {c['no']} 목소리를 못 만들었어요 — 자막만 넣고 계속해요 ({str(e_)[:200]})")
                    pool.shutdown(wait=False, cancel_futures=True)
                cuts = []
                for c in data["cuts"]:
                    no = int(c["no"])
                    media = cut_file(p, no)
                    audio = None
                    if c["kind"] == "image" and c.get("narration"):
                        mine = list((p / "재료").glob(f"{no:02d}_나레이션.*"))
                        if own_voice and mine:
                            wav = p / "work" / f"tts_{no:02d}.wav"
                            (p / "work").mkdir(exist_ok=True)
                            assemble.run(["-i", str(mine[0]), "-ar", "24000", "-ac", "1", str(wav)])
                            audio = wav
                        else:
                            wav = p / "work" / f"v_{cfg.get('tts_voice','Kore')}_{no:02d}.wav"
                            (p / "work").mkdir(exist_ok=True)
                            audio = wav if wav.exists() else None
                    cuts.append(dict(media=media, audio=audio, speed=talk_speed if c["kind"] == "video" else 1.0,
                                     text=ai.sub_text(c) if c["kind"] == "video" else c.get("narration", ""),
                                     extras=[str(x) for x in extra_files(p, no)] if c["kind"] == "image" else []))
                assemble.set_format(fmt)
                if any(c["kind"] == "video" for c in data["cuts"]):
                    assemble.FPS = 30      # 대사 영상이 있으면 부드럽게 30프레임
                cfg2 = dict(cfg)
                if fmt == "longform":   # 가로 영상: 자막은 아래쪽, 한 줄 길게
                    cfg2.update(subtitle_y=0.85, subtitle_size=max(74, int(int(cfg.get("subtitle_size", 92)) * 0.82)), subtitle_chars=22)
                durs = []
                final = assemble.assemble(p, cuts, cfg2, music=music, log=log, durs=durs)
                if len(durs) == len(data["cuts"]):   # 장면별 길이 기록 → 나중에 '이탈 분석'에서 몇 번 장면에서 나갔는지 보여 줌
                    data["durs"] = [round(x, 2) for x in durs]; save_script(p, data)
                chapters_txt = ""
                if fmt == "longform":
                    t_, rows = 0.0, []
                    for c, d_ in zip(data["cuts"], durs):
                        if c.get("chapter"):
                            rows.append(f"{int(t_ // 60)}:{int(t_ % 60):02d} {c['chapter']}")
                        t_ += d_
                    if rows:
                        rows[0] = "0:00 " + rows[0].split(" ", 1)[1]
                        chapters_txt = "\n\n" + "\n".join(rows)   # 목차만 (작업 메모 글자는 넣지 않음 — 설명란에 그대로 붙여도 되게)
                if auto_thumb and not (p / "재료" / "썸네일전용.png").exists():
                    try:
                        log("썸네일 전용 그림(주인공 얼굴 크게) 만드는 중…")
                        make_thumb_image(p, data, fmt)
                    except Exception as e:
                        log(f"  (썸네일 전용 그림은 건너뜀 — 장면 그림으로 만들어요: {str(e)[:80]})")
                make_thumbs(p, data, fmt)
                info = (f"[제목]\n{data.get('title','')}\n\n[설명]\n{data.get('description','')}{chapters_txt}\n\n"
                        f"[태그]\n{data.get('tags','')}\n\n[고정 댓글]\n{data.get('pinned_comment','')}\n\n"
                        "※ 업로드할 때 '변경되거나 합성된 콘텐츠' 질문에 '예'를 체크하세요.\n")
                (p / "업로드정보.txt").write_text(info, encoding="utf-8")
                st.success("완성! 아래에서 확인하세요.")
            except Exception as e:
                st.error(f"오류: {e}")
        fin = p / "완성본.mp4"
        if fin.exists():
            a, b = st.columns([2, 3])
            a.video(str(fin))
            for nm, cap in (("썸네일_A.jpg", "썸네일 A — 글씨 아래"), ("썸네일_B.jpg", "썸네일 B — 다른 장면/글씨판")):
                if (p / nm).exists():
                    show_small(a, p / nm, caption=cap)
            if (p / "썸네일_A.jpg").exists():
                a.caption("두 개 다 올려 두고, 유튜브 '테스트 및 비교'로 더 잘 되는 쪽을 고르세요.")
            if (p / "업로드정보.txt").exists():
                b.text_area("업로드 정보 (복사해서 쓰세요)", (p / "업로드정보.txt").read_text(encoding="utf-8"), height=420)
            if b.button("📂 완성 폴더 열기"):
                open_folder(p)


# ================= 📈 터진 영상·이탈 =================
def _go_follow(u):
    st.session_state["ref_url"] = u
    st.session_state["page"] = "① 분석·대본"

if page == "📈 터진 영상·이탈":
    mode_ = st.radio("무엇을 볼까요?", ["🔥 터진 영상 찾기 (내 분야에서 평소보다 터진 영상)", "📉 이탈 분석 (내 영상 어디서 나갔나)"],
                     horizontal=True, key="yt_mode")
    if mode_.startswith("🔥"):
        st.caption("구독자 많은 채널이 아니라 **그 채널 평소 조회수(최근 영상 중앙값)보다 몇 배 나왔는지**로 줄 세워요. "
                   "작은 채널이 터뜨린 영상이 보여서 따라 할 공식 찾기에 좋아요. 한 번 찾을 때 유튜브 점수 약 300~500점 (하루 1만 점 무료).")
        chs = channels()
        a, b = st.columns([3, 2])
        kw = a.text_input("🔎 분야·주제 (짧게)", key="yt_kw", placeholder="예: 시어머니 사연 / 식당 진상 / 띠별 운세 / 건강 사연")
        ch_name = b.selectbox("우리 채널 (제목 예시를 이 채널에 맞춰요)", list(chs), key="yt_ch")
        c1, c2, c3 = st.columns(3)
        months = c1.selectbox("기간", [1, 3, 6], index=1, format_func=lambda m: f"최근 {m}개월", key="yt_months")
        kind = c2.radio("영상 종류", ["쇼츠", "롱폼 포함 전체"], horizontal=True, key="yt_kind")
        ratio = c3.selectbox("몇 배 이상", [1.5, 2.0, 3.0, 5.0], index=1, format_func=lambda r: f"평소의 {r:g}배 이상", key="yt_ratio")
        if st.button("🔥 터진 영상 찾기", type="primary", disabled=not kw.strip()):
            box = st.empty()
            try:
                hits, nv, nc = yt.find_viral(cfg, kw.strip(), months=months, shorts=(kind == "쇼츠"), min_ratio=ratio,
                                             log=lambda m: box.info(m))
                box.empty()
                st.session_state["yt_hits"] = {"kw": kw.strip(), "hits": hits, "nv": nv, "nc": nc, "ch": ch_name}
                st.session_state.pop("yt_formulas", None)
            except Exception as e:
                box.empty(); st.error(f"오류: {e}")
        res = st.session_state.get("yt_hits")
        if res:
            hits = res["hits"]
            st.markdown(f"**'{res['kw']}'** — 영상 {res['nv']}개 · 채널 {res['nc']}곳을 살펴서 **터진 영상 {len(hits)}개**를 찾았어요.")
            if not hits:
                st.warning("기준을 넘은 영상이 없어요. '몇 배 이상'을 낮추거나 기간을 늘려 보세요.")
            for i, h in enumerate(hits[:30], 1):
                with st.container(border=True):
                    x, y = st.columns([1, 4])
                    if h.get("thumb"):
                        x.image(h["thumb"], width="stretch")
                    y.markdown(f"**{i}. {h['title']}**  \n"
                               f"🔥 **평소의 {h['ratio']:g}배** · 조회수 {h['views']:,}회 (채널 평소 {h['median']:,}회) · "
                               f"{h['channel']} (구독 {h['subs']:,}) · {h['published']} · {h['secs']}초")
                    u1, u2 = y.columns(2)
                    u1.link_button("▶ 유튜브에서 보기", h["url"], width="stretch")
                    u2.button("🎭 이 영상으로 대본 만들기", key=f"yt_go_{h['id']}", width="stretch",
                              on_click=_go_follow, args=(h["url"],), help="① 분석·대본 화면의 링크 칸에 넣어 줘요")
            if hits:
                if st.button("🧠 제목 공식 묶고 우리 채널용 제목 뽑기 (클로드)"):
                    try:
                        with st.spinner("제목 공식 정리 중… (20~40초)"):
                            ch = channels().get(res["ch"], {})
                            desc = f"{res['ch']} — " + " ".join(str(r) for r in (ch.get("rules") or [])[:3])[:600]
                            st.session_state["yt_formulas"] = yt.name_formulas(cfg, res["kw"], hits, desc)
                    except Exception as e:
                        st.error(f"오류: {e}")
                f = st.session_state.get("yt_formulas")
                if f:
                    st.subheader("📚 제목 공식")
                    for fm in f.get("formulas", []):
                        st.markdown(f"- **{fm.get('name','')}** ({', '.join(str(n) for n in fm.get('nos', []))}번) — {fm.get('common','')}")
                    st.subheader("✅ 우리 채널에 쓸 공식 3개")
                    for pk in f.get("picks", []):
                        st.markdown(f"**{pk.get('name','')}** — {pk.get('why','')}")
                        for t in pk.get("titles", []):
                            st.code(t, language=None)
                    st.caption("※ 공식 이름은 제목 문구로 나눈 것일 뿐, 그게 터진 이유라는 뜻은 아니에요.")
    else:
        st.markdown("**시청 지속 파일 받는 법**: 유튜브 스튜디오 → 영상 선택 → **분석** → **고급 모드** → "
                    "'시청 지속' 관련 지표 → 오른쪽 위 **내보내기 → CSV**. (메뉴 이름은 조금 바뀔 수 있어요)")
        up = st.file_uploader("📄 시청 지속 CSV 올리기", type=["csv"], key="ret_csv")
        plist = projects()
        opts = ["(대본 없이 숫자만 보기)"] + [x.name for x in plist]
        pj = st.selectbox("이 영상의 프로젝트 (고르면 '몇 번 장면에서 나갔는지'까지 봐요)", opts, key="ret_proj")
        secs = st.number_input("영상 길이(초) — 프로젝트를 고르면 자동", min_value=0, value=0, step=1, key="ret_secs")
        if up is not None and st.button("📉 이탈 분석하기", type="primary"):
            try:
                pts = yt.read_retention(up.getvalue())
                data = load_script(config.PROJECTS / pj) if pj != opts[0] else None
                total = sum(data.get("durs") or []) if data else 0
                total = total or secs or None
                summ = yt.retention_summary(pts, total)
                script_text = ""
                if data:
                    t_ = 0.0
                    rows = []
                    for c, d_ in zip(data.get("cuts", []), data.get("durs") or [None] * len(data.get("cuts", []))):
                        tm = f"{int(t_ // 60)}:{int(t_ % 60):02d}" if d_ else "?"
                        rows.append(f"{c.get('no')}번 [{tm}] {ai.full_line(c) or c.get('text', '')}")
                        t_ += d_ or 0
                    script_text = "\n".join(rows)
                    for cl in summ["cliffs"]:
                        c = yt.cut_at(data, cl["from_pct"])
                        if c:
                            cl["scene"] = f"{c.get('no')}번 장면: {(ai.full_line(c) or c.get('text', ''))[:60]}"
                st.session_state["ret_res"] = {"pts": pts, "summ": summ, "script": script_text, "has_durs": bool(data and data.get("durs"))}
                st.session_state.pop("ret_adv", None)
            except Exception as e:
                st.error(f"오류: {e}")
        rr = st.session_state.get("ret_res")
        if rr:
            s_ = rr["summ"]
            st.line_chart({"남은 시청자 %": {round(p, 1): v for p, v in rr["pts"]}}, x_label="영상 위치 (%)", y_label="남은 시청자 %")
            m1, m2, m3 = st.columns(3)
            m1.metric(s_["hook_label"], f"{s_['after_hook']}%")
            m2.metric("절반 지점", f"{s_['half']}%")
            m3.metric("끝까지", f"{s_['end']}%")
            if s_["cliffs"]:
                st.markdown("**📉 크게 빠진 곳**")
                for cl in s_["cliffs"]:
                    st.markdown(f"- **{cl['time']}** : {cl['before']}% → {cl['after']}% (−{cl['drop']}%)"
                                + (f"  · {cl['scene']}" if cl.get("scene") else ""))
            if not rr["has_durs"] and rr["script"]:
                st.caption("이 프로젝트는 장면별 시간 기록이 없어요 (예전에 만든 영상). ③ 완성 영상을 다시 만들면 다음부터 장면 번호까지 나와요.")
            if st.button("🧠 왜 나갔는지 · 다음에 고칠 점 (클로드)"):
                try:
                    with st.spinner("분석 중…"):
                        st.session_state["ret_adv"] = yt.retention_advice(cfg, s_, rr["script"])
                except Exception as e:
                    st.error(f"오류: {e}")
            adv = st.session_state.get("ret_adv")
            if adv:
                st.info(adv.get("verdict", ""))
                for c in adv.get("cliffs", []):
                    st.markdown(f"- **{c.get('time','')}** {c.get('scene','')}  \n  왜: {c.get('why','')}  \n  👉 {c.get('fix','')}")
                st.success(f"다음 영상에서 딱 하나만: {adv.get('one_fix','')}")

# ================= ⚙️ 설정 =================
if page == "⚙️ 설정":
    st.markdown("키는 이 컴퓨터의 settings.json 에만 저장되고, 인터넷(GitHub)에는 올라가지 않습니다.")
    new = dict(cfg)
    new["google_api_key"] = st.text_input("구글 AI Studio 키", cfg["google_api_key"], type="password")
    new["anthropic_api_key"] = st.text_input("Anthropic(클로드) 키", cfg["anthropic_api_key"], type="password")
    new["youtube_api_key"] = st.text_input("유튜브 키 (📈 터진 영상 찾기용 · 비우면 구글 키를 그대로 씀)", cfg.get("youtube_api_key", ""), type="password")
    with st.expander("유튜브 키 만드는 법 (처음 한 번, 무료)"):
        st.markdown(YT_KEY_HELP)
    with st.expander("모델 이름 (보통은 그대로 두세요)"):
        for k in ["claude_model", "gemini_text_model", "gemini_image_model", "gemini_tts_model", "veo_model"]:
            new[k] = st.text_input(k, cfg[k])
        new["video_seconds"] = 8   # 대사 영상은 모두 8초 (플로우에서 4초·6초는 만들어지지 않음)
    names_ = list(ART_STYLES)
    new["art_style"] = st.radio("🎨 그림 느낌", names_, horizontal=True,
                                index=names_.index(cfg.get("art_style", "반실사 일러스트")) if cfg.get("art_style", "반실사 일러스트") in names_ else 0)
    new["brighten"] = st.slider("☀️ 화면 밝게 (완성 영상에서 그림·영상을 환하게 보정, 0 = 보정 안 함)", 0, 10,
                                int(cfg.get("brighten", 2)))
    new["image_size"] = st.radio("그림 해상도 (자동 그림)", ["1K", "2K"], horizontal=True,
                                 index=["1K", "2K"].index(cfg.get("image_size", "2K")) if cfg.get("image_size", "2K") in ("1K", "2K") else 1,
                                 help="1K = 비용 절약(롱폼 추천), 2K = 더 선명(쇼츠 썸네일용)")
    with st.expander("🔊 나레이션 목소리 고르기 (들어 보기)", expanded=True):
        VOICES = {
            "Kore": "여성 · 단단하고 또렷함", "Aoede": "여성 · 산뜻하고 가벼움", "Leda": "여성 · 젊고 밝음",
            "Zephyr": "여성 · 밝고 경쾌함", "Sulafat": "여성 · 따뜻함", "Despina": "여성 · 부드러움",
            "Gacrux": "여성 · 차분하고 성숙함", "Vindemiatrix": "여성 · 다정하고 온화함", "Achernar": "여성 · 부드럽고 차분함",
            "Charon": "남성 · 설명하듯 차분함", "Puck": "남성 · 밝고 경쾌함", "Orus": "남성 · 단단함",
            "Fenrir": "남성 · 흥분된·생동감", "Achird": "남성 · 친근함", "Algenib": "남성 · 걸걸하고 굵음",
            "Schedar": "남성 · 고르고 담담함", "Sadaltager": "남성 · 지적이고 믿음직함", "Enceladus": "남성 · 숨결 섞인 낮은 톤",
        }
        cur = cfg.get("tts_voice", "Kore")
        names = list(VOICES) + ([cur] if cur not in VOICES else [])
        new["tts_voice"] = st.selectbox("목소리", names, index=names.index(cur),
                                        format_func=lambda v: f"{v} — {VOICES.get(v, '직접 입력한 목소리')}")
        new["tts_style"] = st.text_area("말투 지시", cfg["tts_style"])
        sample = st.text_input("들어 볼 문장", "그날 밤, 어머니는 아무 말 없이 밥상을 차리셨습니다. 그런데 그 밥그릇은… 아버지 것이었습니다.")
        sdir = config.ROOT / "voice_samples"; sdir.mkdir(exist_ok=True)
        if st.button("🔊 이 목소리로 들어 보기 (한 번에 1~2원)"):
            import hashlib
            key = hashlib.md5(f"{new['tts_voice']}|{new['tts_style']}|{sample}".encode()).hexdigest()[:10]
            out = sdir / f"{new['tts_voice']}_{key}.wav"
            try:
                if not out.exists():
                    with st.spinner("목소리 만드는 중…"):
                        ai.make_tts(dict(cfg, **new), sample, out)
                st.audio(str(out))
                st.caption("마음에 들면 아래 '💾 설정 저장'을 누르세요. 다음 영상부터 이 목소리로 나와요.")
            except Exception as e:
                st.error(f"오류: {e}")
    with st.expander("자막·음악"):
        new["font_path"] = st.text_input("자막 글꼴 파일", cfg["font_path"])
        new["subtitle_size"] = st.slider("자막 크기", 60, 130, int(cfg["subtitle_size"]))
        new["subtitle_y"] = st.slider("자막 높이 (0.5=정중앙)", 0.3, 0.8, float(cfg["subtitle_y"]))
        new["music_volume"] = st.slider("배경음악 음량", 0.05, 1.0, float(cfg["music_volume"]))
    if st.button("💾 설정 저장", type="primary"):
        config.save(new); st.session_state["saved_msg"] = True; st.rerun()
    if st.session_state.pop("saved_msg", False):
        st.success("✅ 저장했어요. (키는 이 컴퓨터에만 저장됩니다)")
    if st.button("🔌 구글 연결 시험 (쓸 수 있는 모델 목록 보기)"):
        try:
            ms = ai.list_google_models(new)
            st.success(f"연결 성공! 모델 {len(ms)}개")
            st.code("\n".join(m for m in ms if any(k in m for k in ["gemini", "veo", "imagen", "tts", "omni"])))
        except Exception as e:
            st.error(f"연결 실패: {e}")

# ---- 느린 곳 찾기용: 화면 하나 그리는 데 걸린 시간 ----
st.divider()
st.caption(f"⏱ 이 화면 준비 {(_T1 - _T0):.1f}초 + 그리기 {(time.time() - _T1):.1f}초  (느리면 이 숫자를 Claude에게 알려 주세요)")
