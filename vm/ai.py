"""AI 호출 모음 — 영상 분석(제미나이), 대본(클로드), 이미지·영상·목소리(구글)."""
import base64, json, re, time, wave
from pathlib import Path


# ---------------- 공통 ----------------
def _gclient(cfg):
    from google import genai
    if not cfg.get("google_api_key"):
        raise RuntimeError("설정에서 구글 AI Studio 키를 넣어 주세요.")
    from google.genai import types
    # 구글 프로그램 새 버전은 기본 주소(v1)가 바뀌어 목소리 설정(speechConfig)을 못 씀 → v1beta로 고정
    return genai.Client(api_key=cfg["google_api_key"], http_options=types.HttpOptions(api_version="v1beta", timeout=120_000))  # 2분 넘게 대답 없으면 멈추지 말고 다음으로


def _claude(cfg, prompt, max_tokens=8000):
    import anthropic
    if not cfg.get("anthropic_api_key"):
        raise RuntimeError("설정에서 Anthropic 키를 넣어 주세요.")
    c = anthropic.Anthropic(api_key=cfg["anthropic_api_key"])
    # 새 모델이 기본으로 '속으로 생각하기'에 출력 한도를 다 써 버려 비용만 나가고 글이 잘리는 일 방지 → 생각 끄기
    kw = dict(model=cfg["claude_model"], max_tokens=max_tokens, messages=[{"role": "user", "content": prompt}])
    if not cfg.get("claude_thinking"):
        kw["thinking"] = {"type": "disabled"}
    def _call(kw):
        if max_tokens > 8000:   # 긴 대본(롱폼)은 끊기지 않게 스트리밍으로 받기
            with c.messages.stream(**kw) as st_:
                return st_.get_final_message()   # get_final_text()는 새 모델이 '생각' 블록만 돌려주면 오류가 나서 직접 꺼냄
        return c.messages.create(**kw)
    try:
        r = _call(kw)
    except anthropic.BadRequestError as e:
        if "thinking" in kw and "thinking" in str(e).lower():
            kw.pop("thinking"); r = _call(kw)
        else:
            raise
    text = "".join(getattr(b, "text", "") for b in r.content if getattr(b, "type", "") == "text").strip()
    if getattr(r, "stop_reason", "") == "max_tokens" and max_tokens < 64000:
        # 답이 중간에 잘림(새 모델은 먼저 '생각'하느라 글자 수를 많이 씀) → 잘린 채 쓰면 롱폼 본문(그림 컷)이 통째로 빠지므로 넉넉하게 다시
        return _claude(cfg, prompt, max_tokens=min(64000, max(16000, max_tokens * 2)))
    if not text:
        raise RuntimeError("Claude가 빈 답을 보냈어요. 잠시 뒤 다시 눌러 주세요.")
    return text


def _json_from(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        # 답이 길어서 끝(})이 잘린 경우 — 잘린 곳까지라도 고쳐서 읽기
        i = text.find("{")
        if i >= 0:
            try:
                import json_repair
                fixed = json_repair.loads(text[i:])
                if isinstance(fixed, dict) and fixed:
                    return fixed
            except Exception:
                pass
        raise RuntimeError("AI 답에서 대본(JSON)을 찾지 못했어요. 다시 눌러 주세요."
                           + (f" (AI 답 앞부분: {text.strip()[:120]})" if text and text.strip() else " (AI 답이 비어 있어요)"))
    raw = m.group(0)
    try:
        return json.loads(raw)
    except Exception:
        # 대사 따옴표 등으로 JSON이 살짝 깨졌을 때 자동으로 고쳐서 읽기
        try:
            import json_repair
            fixed = json_repair.loads(raw)
            if isinstance(fixed, dict) and fixed:
                return fixed
        except Exception:
            pass
        raise


FALLBACK_TEXT = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-pro-latest", "gemini-3.1-pro-preview"]


def _with_retry(fn, models):
    """구글이 '사용자 많음(503)'일 때 잠깐 쉬었다 다시, 그래도 안 되면 다른 모델로."""
    last = None
    seen = []
    errs = {}
    for m in models:
        if not m or m in seen:
            continue
        seen.append(m)
        for wait in (0, 5, 15):
            if wait:
                time.sleep(wait)
            try:
                return fn(m)
            except Exception as e:
                last = e
                msg = str(e)
                errs[m] = msg[:160]
                if "402" in msg or "prepayment credits are depleted" in msg:
                    raise RuntimeError("구글 충전금(선불 크레딧)을 다 썼어요. ai.studio/projects 에서 충전해 주세요. "
                                       "충전 전에는 그림은 플로우에서 만들어 올리면 돼요(무료).")
                if "exceeded your current quota" in msg or "billing" in msg:
                    if "limit: 0" in msg or "free_tier" in msg.lower():
                        raise RuntimeError("구글 무료 한도로는 이 기능(그림·목소리)을 쓸 수 없어요. AI Studio에서 결제(Billing)를 켜거나, 플로우에서 만들어 올려 주세요.")
                    # 결제는 켜져 있는데 '1분당 횟수' 한도에 걸림 → 1분쯤 쉬었다 같은 모델로 다시
                    for w2 in (30, 45, 60):
                        time.sleep(w2)
                        try:
                            return fn(m)
                        except Exception as e2:
                            last = e2
                            if "exceeded your current quota" not in str(e2):
                                break
                    raise RuntimeError("구글 사용 한도에 걸렸어요. ① 1분당 횟수 한도면 몇 분 뒤 다시 누르면 이어서 만들어요 "
                                       "(이미 만든 건 그대로 둠). ② AI Studio에서 정한 월 사용 한도(지출 한도)에 닿았으면 한도를 올려 주세요. ("
                                       + str(last)[:200] + ")")
                if any(k in msg for k in ("404", "NOT_FOUND", "no longer available", "not supported",
                                          "Unknown name", "Cannot find field")):
                    break  # 이 모델은 못 씀 → 바로 다음 모델로
                if not any(k in msg for k in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "overloaded", "500")):
                    raise
    raise RuntimeError("구글 모델을 쓸 수 없어요(바쁘거나 막힘). 몇 분 뒤 다시 눌러 주세요. 계속되면 이 화면을 Claude에게 보내 주세요.\n"
                       + "\n".join(f"• {k}: {v}" for k, v in errs.items()))


# ---------------- 1. 잘 되는 영상 분석 ----------------
ANALYZE_PROMPT = """당신은 한국 유튜브 쇼츠·롱폼 성공 분석가입니다. 이 영상을 처음부터 끝까지 보고 듣고, 아래 형식의 한국어 보고서를 써 주세요.
60대도 읽기 쉬운 말로, 시간은 "0:07"처럼 표시하세요.

## 한 줄 요약
## 첫 3초 후킹 (무슨 장면·말로 붙잡았나)
## 장면 흐름 시간표 (시간 — 장면 — 대사/나레이션 요지 — 감정)
## 반전 지점 (몇 초에, 무엇이 뒤집혔나)
## 잘된 점 (장점) 5가지
## 아쉬운 점 (단점) 3가지 — 지루하거나 이탈할 만한 구간
## 제목·썸네일 공식 (쓰인 단어, 구도, 숫자)
## 우리 채널에 가져올 공식 5가지 — "구조"만, 줄거리·대사 베끼기 금지
"""


FOLLOW_PROMPT = """당신은 한국 유튜브 쇼츠 상황극 분석가입니다. 이 영상을 처음부터 끝까지 보고 듣고, 똑같은 흐름의 상황극을 '다른 배우·다른 대사'로 다시 찍을 수 있게
아래 형식의 한국어 '장면 설계도'를 써 주세요. 60대도 읽기 쉬운 말로, 시간은 "0:07"처럼 표시하세요.

## 한 줄 요약 (누가, 무슨 상황에서, 무엇이 뒤집혀, 어떻게 끝나나)
## 형식 (아주 정확하게 — 이대로 다시 찍습니다)
- 영상 종류: ① 혼자 카메라 보고 말하는 설명·이야기 영상 / ② 두 사람 이상이 대화하는 상황극 / ③ 그림·화면 위 나레이션 / ④ 섞임 — 중 하나
- 화면에 나오는 사람 수: 몇 명 (말하는 사람 몇 명)
- 전체 길이: 몇 초
- 장면(컷) 수: 몇 개 — 장면 하나는 화면이 바뀌는 단위
- 자막·글자 화면 특징
## 왜 조회수가 터졌나 (3가지)
## 등장인물 (역할 — 나이대·성별 — 성격·말투 — 이야기에서 맡은 일)
## 첫 3초 후킹 (무슨 장면·말로 붙잡았나)
## 장면 설계도 — 장면마다 한 줄씩, 빠짐없이 순서대로
- 시간 | 누가 누구에게 | 대사의 '뜻'만 (문장 그대로 옮기지 말 것) | 행동·표정 | 카메라 (얼굴 클로즈업/투샷 등) | 보는 사람이 느끼는 감정
## 반전 지점 (몇 초에, 무엇이 뒤집혔나)
## 결말 (마지막 장면과 여운)
## 이 흐름의 공식 한 줄 (예: 무시 → 정체 공개 → 통쾌)
"""


def youtube_watch_url(url):
    """쇼츠·짧은 주소·모바일 주소를 구글이 읽을 수 있는 기본 주소(watch?v=)로 바꿈. 유튜브가 아니면 None"""
    import re
    u = (url or "").strip()
    m = re.search(r"(?:youtube\.com/(?:shorts/|watch\?(?:.*&)?v=|embed/|live/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})", u)
    return f"https://www.youtube.com/watch?v={m.group(1)}" if m else None


def _upload_video(client, path):
    """내 컴퓨터의 영상 파일을 구글에 올리고, 읽을 준비가 될 때까지 기다림"""
    import time as _t
    f = client.files.upload(file=str(path))
    for _ in range(90):   # 최대 3분
        st_ = str(getattr(f, "state", "") or "")
        if "ACTIVE" in st_:
            return f
        if "FAILED" in st_:
            raise RuntimeError("영상 파일을 구글이 읽지 못했어요. mp4 파일로 다시 올려 주세요.")
        _t.sleep(2)
        f = client.files.get(name=f.name)
    raise RuntimeError("영상 파일 준비가 너무 오래 걸려요. 잠시 뒤 다시 해 주세요.")


def analyze_youtube(cfg, url, extra="", follow=False, video_path=None):
    from google.genai import types
    client = _gclient(cfg)
    if video_path:   # 인스타 릴스·네이버 클립 등은 영상 파일로 받아서 분석
        vf = _upload_video(client, video_path)
        vpart = types.Part(file_data=types.FileData(file_uri=vf.uri, mime_type=vf.mime_type or "video/mp4"))
    else:
        yt = youtube_watch_url(url)
        if not yt:
            raise ValueError("주소로는 유튜브 영상만 분석할 수 있어요. 인스타 릴스·네이버 클립·틱톡은 영상을 휴대폰에 저장한 뒤 "
                             "'또는 영상 파일 올리기' 칸에 mp4 파일을 올려 주세요.")
        vpart = types.Part(file_data=types.FileData(file_uri=yt))
    contents = types.Content(parts=[
        vpart,
        types.Part(text=(FOLLOW_PROMPT if follow else ANALYZE_PROMPT) + (f"\n참고 메모: {extra}" if extra else "")),
    ])
    try:
        r = _with_retry(lambda m: client.models.generate_content(model=m, contents=contents),
                        [cfg["gemini_text_model"]] + FALLBACK_TEXT)
    except Exception as e:
        if "Cannot fetch content" in str(e) or "INVALID_ARGUMENT" in str(e):
            raise ValueError("이 유튜브 영상은 구글이 열어 볼 수 없어요. 비공개·일부공개·연령 제한·회원 전용 영상이거나 막 올라온 영상일 수 있어요. "
                             "다른 공개 영상 주소를 넣거나, 주소는 비우고 아래 '주제·메모' 칸에 내용을 적어 주세요.") from e
        raise
    return (r.text or "").strip()



# ---------------- 그림 행동지침 (나레이션과 딱 맞는 그림) ----------------
# 우리 영상은 대부분 '그림 + 나레이션'이라, 그림이 나레이션 그 순간을 보여 줘야 시청자가 넘기지 않음
IMAGE_RULES_KO = """[그림 행동지침 — 모든 그림(visual·shots)에 반드시]
1) 나레이션 그 순간을 그대로: 나레이션 문장에 나오는 동작·물건·표정을 그림에 그대로 넣는다. 전화했다 → 휴대폰을 귀에 댄 얼굴, 봉투를 열었다 → 봉투를 여는 손과 놀란 얼굴, 울컥했다 → 눈물 고인 눈. 나레이션에 없는 엉뚱한 장면 금지.
2) 눈은 항상 뜨고 감정이 보이게: 눈 감은 얼굴 금지(잠든 장면만 예외). 놀란 눈, 눈물 고인 눈, 노려보는 눈, 웃는 눈처럼 그 순간 감정이 눈에서 읽히게. 무표정 금지.
3) 배경은 흐리고 단순하게: 인물 뒤는 흐리게(얕은 심도), 이름 없는 다른 사람·손님·지저분한 물건을 넣지 않는다. 장소는 setting에 적은 그곳 그대로.
4) 화면을 꽉 채우는 비율: 쇼츠는 세로 9:16, 롱폼은 가로 16:9 — 다른 비율로 그리거나 위아래·양옆을 비워 두지 않는다.
5) 한 나레이션의 그림 3장(visual → shots 2장)은 구도를 바꿔 가며: 얼굴 클로즈업 → 손·물건 클로즈업 → 상대의 반응 얼굴처럼 같은 구도를 연달아 쓰지 않는다.
6) 첫 컷 그림은 이야기에서 가장 강렬한 한 순간(가장 큰 감정의 얼굴 또는 열쇠 물건을 내미는 손)으로, 선명하게."""
IMAGE_RULES_EN = ("Show exactly the moment the narration describes (the action, object and emotion in that sentence). "
                  "Eyes OPEN and clearly expressive (no closed eyes unless sleeping, no blank face). "
                  "Background softly blurred and simple, no extra unnamed people, no clutter. "
                  "Fill the whole frame in the target aspect ratio — no borders, no empty bands.")

# ---------------- 2. 우리식 대본 ----------------
SCRIPT_PROMPT = """당신은 조회수가 잘 나오는 한국 유튜브 스토리 쇼츠 작가입니다.
아래 [채널 규칙]을 반드시 지켜 새 대본을 쓰세요.

[채널] {name}
[채널 규칙]
{rules}

{ref_rule}
{analysis}

[대표님 요청 주제/메모]
{topic}

아래 JSON 하나만 출력하세요. 다른 말은 쓰지 마세요.
{{
 "core": "이 이야기의 핵심 한 줄 — 가장 먼저 정하고 모든 컷을 여기에 맞춘다: 누가 무엇 때문에 부딪히다가 → (단 하나의 반전) 알고 보니 무엇이었고 → 그래서 무엇이 바뀌었나. 예) 이사 가자는 남편과 못 떠난다는 아내 → 알고 보니 아내는 남편이 처음 사 준 반지를 이 동네 금은방에 맡겨 두고 매달 조금씩 찾아오고 있었다 → 남편이 그 반지를 찾아와 다시 끼워 준다",
 "title_options": ["제목 후보 3개 — 궁금해서 누르게. 다양성 카드가 있으면 그 '제목 형식'을 따른다 (범인·경찰·사기·죽음 같은 범죄·사건 말 금지 — 유튜브가 추천을 줄임)"],
 "description": "유튜브 설명 3~4줄 (줄바꿈은 \\n)",
 "tags": "쉼표로 구분한 태그 한 줄 (15개 안팎)",
 "pinned_comment": "고정 댓글 한 줄",
 "thumbnail": ["윗줄 10자 이내(흰 글씨, 상황)", "핵심 8자 이내(노란 큰 글씨, 반전·비밀)", ""],
 "music_mood": "배경음악 분위기 한 줄",
 "cast": "인물 고정표(한국어, 사람마다 한 줄, ' / '로 구분): 역할=나이·머리(길이·가르마·묶음·색)·얼굴 표시 한 가지(안경·점·보조개 등)·옷(종류+정확한 한 가지 색, 무늬 없음) — 예) 며느리=30대·어깨 아래 긴 생머리 낮게 하나로 묶음·오른쪽 눈 밑 작은 점·노란 니트 / 시어머니=60대·짧은 회색 파마·금테 안경·진분홍 카디건. 모든 그림·영상에서 이 모습 그대로",
 "characters": "등장인물 외모 설명(cast와 똑같은 내용을 영어로, 사람마다 머리 모양·얼굴 표시·옷 종류와 정확한 색까지)(영어, 모든 장면에서 같은 사람으로 보이게): 나이·머리·옷 — 실제 나이보다 5~10살 젊어 보이게, 단정하고 깨끗한 옷 — 옷은 인물마다 서로 겹치지 않는 또렷하고 선명한 한 가지 대표 색(예: 엄마 진분홍 카디건, 아들 쨍한 파란 셔츠, 며느리 노란 니트, 사장님 초록 앞치마; 회색·베이지·검정 같은 흐린 색 금지)을 정해 끝까지 같은 옷",
 "voices": "인물별 고정 목소리(영어, 대사 영상마다 똑같이 붙여서 같은 목소리가 나게): 사람마다 나이·높낮이·빠르기·말투 — 예) the mother-in-law: calm, low-pitched, slightly husky voice of a woman in her late 60s, slow and warm; the daughter-in-law: soft mid-pitched voice of a woman in her 30s, gentle and polite",
 "setting": "고정 배경(영어, 이야기 전체 장소는 1~2곳만 — 장면마다 다른 방·다른 집으로 바뀌지 않게): 예) the same bright modern hanok-style living room with paper lattice sliding doors, a long low wooden table, warm daylight",
 "props": "이야기의 열쇠 물건(영어, 장면마다 모양·색·크기가 똑같이 보이게 아주 구체적으로; 없으면 빈칸): 예) an old palm-sized off-white ceramic rice bowl with one dark crack line on the rim and faint brown stains",
 "cuts": [
  {{"no": 1, "kind": "video", "line": "대사(따옴표 없이 — 8초 영상, 띄어쓰기 포함 22~32자. 두 사람이 주고받으면 먼저 말하는 사람 몫만)", "speaker": "누가 누구에게", "speaker_en": "English: ONLY the person who speaks + look, e.g. the daughter-in-law (woman in her 30s, ponytail, beige cardigan)", "line2": "(선택) 같은 8초 안에 상대가 받아치는 대사 — 없으면 빈칸. line+line2 합쳐 22~32자", "speaker2": "(line2가 있을 때) 받아치는 사람", "speaker2_en": "(line2가 있을 때) English: the second speaker + look", "acting": "이 대사의 감정 강도·말투·몸동작 한 줄(예: 참다가 폭발하듯 목소리가 커지며 서류를 탁 내려놓는다 / 떨리는 목소리로 천천히, 끝에 울컥)", "acting_en": "same in English", "narration": "", "visual": "영어 장면 묘사: 말하는 사람 얼굴을 아주 가깝게(얼굴이 화면을 거의 채움, 눈동자까지 또렷), 듣는 상대는 카메라 앞쪽에 어깨·뒷머리만 걸쳐 보이게(over-the-shoulder, 두 사람이 마주 봄 — 상대가 말하는 사람 뒤에 서 있으면 안 됨)"}},
  {{"no": 2, "kind": "image", "line": "", "speaker": "", "narration": "나레이션 90~130자", "visual": "영어: 나레이션 앞부분 내용에 맞는 화면", "shots": ["영어: 나레이션 가운데 내용에 맞는 화면(그 사람의 반응 얼굴 또는 그 순간의 음식·물건)", "영어: 나레이션 끝부분 내용에 맞는 화면"]}}
 ]
}}
cuts는 정확히 {ncuts}개, 규칙의 컷 구성을 따르세요.
line(대사)과 visual에는 돈·현금·병원·진료·수술·피·죽음·내놔·때리다·경찰 같은 격한 말을 쓰지 말고 부드러운 말로 바꿔 쓰세요(영상 도구가 거부함). 나레이션은 그대로 써도 됩니다.
그림+나레이션 컷(정지 화면)의 visual은 반드시 둘 중 하나로 쓰세요: ① 이 이야기의 열쇠 물건·그 장소의 소품 클로즈업(props·setting에 적은 것, 화면 가득) ② 인물 얼굴 아주 가까운 클로즈업(얼굴이 화면을 거의 채우고, 눈동자까지 보여 감정이 읽히게). 멀리서 사람 형체만 보이는 장면은 절대 쓰지 마세요. 옛날 이야기라도 인물은 단정하고 깔끔하게(옷·얼굴 깨끗하게) 묘사하세요. [인물·연기 원칙] 등장인물은 될 수 있으면 최소로 — 이야기 전체에 2명(많아야 3명), 한 장면에는 한 사람 위주. 대사(video) 컷 visual에는 아주 가까운 클로즈업과 함께 세밀한 표정 연기(눈썹·눈빛·입꼬리가 감정에 따라 바뀜)와 큰 몸짓(손바닥을 펴 보이기, 몸을 앞으로 기울이기, 놀라 손으로 입 가리기, 손가락으로 짚어 보이기 등)을 영어로 구체적으로 적으세요. [화면 원칙] 대사(video) 컷 = 말하는 사람 얼굴 클로즈업. 나레이션(image) 컷 = 나레이션 내용에 딱 맞는 화면: 나레이션이 말하는 그 사람의 반응·표정, 또는 그 순간의 분위기(그 음식, 그 물건, 그 자리)를 보여 준다. 나레이션과 상관없는 엉뚱한 장면 금지. image 컷은 화면이 5~6초마다 바뀌어야 하므로 visual(나레이션 앞부분) + shots 2개(가운데, 끝부분) — 나레이션을 3등분해 그 순서대로 그 내용에 맞는 화면을 쓰세요. 각 컷의 visual은 대부분 인물 상반신이 가깝게 보이는 구도(medium close-up)로 쓰고, 넓게 멀리 찍는 구도는 피하세요. 각 컷의 visual에는 등장 인물을 이름 대신 '역할 + 짧은 외모'로 매번 다시 적고(예: the mother-in-law — 60s, short grey hair, navy hanbok / the new team leader — man in his 30s, neat black hair, grey suit; 이름은 유명인 이름과 겹치면 영상 도구가 거부하므로 visual·speaker_en에 절대 쓰지 말 것), 모든 인물은 Korean으로 쓰세요. 모든 인물은 20세 이상 성인으로만 — 아이·청소년·학생·교복은 쓰지 마세요(영상 도구가 미성년자 영상을 거부함). 자녀·손주가 나오는 이야기는 20대 대학생·직장인 자녀로 바꾸세요. 이름 없는 새 인물(웨이터·손님 등)은 얼굴이 안 보이게 흐릿한 배경으로만. 각 컷의 visual에는 시대·장소를 구체적으로 쓰세요(예: 1970s shabby thatched-roof mountain tavern, small dim-free room with paper doors). 각 컷의 visual은 서로 확실히 달라야 합니다 — 장소·행동·카메라 구도(얼굴 클로즈업/어깨 너머 투샷/손·음식·물건 클로즈업 등 — 전신·멀리 찍기 금지)·등장인물 조합을 컷마다 바꾸고, 같은 문장을 되풀이하지 마세요. [볼거리 원칙] 모든 그림에는 눈이 가는 볼거리가 하나 있어야 합니다: 감정이 터진 얼굴(눈물 고인 눈, 깜짝 놀란 눈, 떨리는 입술, 활짝 웃는 얼굴, 굳은 표정) 또는 이야기의 열쇠가 되는 물건·음식의 아주 가까운 클로즈업(그 이야기의 열쇠 물건을 손에 꼭 쥔 모습 등 — 예시를 그대로 따라 쓰지 말고 이번 이야기 물건으로). 무표정하게 앉아 있는 사람, 사람 없는 빈 가게·부엌, 손님이 여럿 보이는 가게 전경은 쓰지 마세요. visual에 그 순간의 표정을 꼭 영어로 적으세요(e.g. eyes welling with tears, stunned wide eyes).
""" + IMAGE_RULES_KO


LONG_SCRIPT_PROMPT = """당신은 시청자가 20~30분 동안 한 번도 넘기지 못하는 한국 '주말 드라마' 작가 겸 유튜브 오디오 드라마 작가입니다.
화면은 맨 앞 2~3컷만 실제 대사 영상이고, 나머지는 이야기에 맞는 장면 그림 + 나레이션(인물 대사를 많이 포함)으로 진행됩니다.
아래 [채널 규칙]을 지키세요.

[채널] {name}
[채널 규칙]
{rules}

{ref_rule}
{analysis}

[대표님 요청 주제/메모 — 줄거리가 주어지면 그 줄거리를 살려 더 길고 긴장감 있게 키우세요]
{topic}

[이야기 핵심 — 가장 먼저 정할 것]
- 다 본 시청자가 '아, 그런 이야기구나' 하고 한 문장으로 말할 수 있어야 한다. core에 먼저 적고 모든 장·컷을 거기에 맞춘다.
- core = 주인공 + 그를 무시하거나 몰아붙이는 상대 + 시청자가 끝까지 기다리는 '뒤집힘' + 결말에서 바뀌는 것. 이 한 줄에 필요 없는 인물·사건·물건은 넣지 않는다.

[긴장감 설계 — 반드시 지킬 것]
- 드라마처럼 '장면'으로 보여 준다: 설명보다 인물끼리 주고받는 대사로 갈등을 보여 준다. 나레이션 한 컷 안에 대사가 2~4번 오가게.
- 30초마다 새 정보·의심·오해·위기 중 하나가 나온다. 시청자가 '그래서 어떻게 되는데?'를 계속 묻게.
- 처음부터 마지막 반전으로 이어질 복선 하나를 깔고(다양성 카드가 있으면 그 '반전 유형'으로), 작은 단서를 장마다 하나씩 흘린다. '몇십 년 전 비밀'로만 반전을 만들지 말 것.
- 악역·오해하는 인물을 분명히 두고, 주인공이 점점 몰리다가 마지막 장에서 통쾌하게 뒤집힌다.
- 큰 반전은 마지막 장에 단 하나. 가운데 장들은 반전 대신 위기가 점점 커진다(주인공이 몰리고, 시청자는 '언제 뒤집히나' 기다리며 본다). 반전 위에 또 반전, 설명이 필요한 꾸민 장치 금지.
- 장 마지막 컷은 반드시 절벽 끝에서 끊는다: '그 순간, 문이 열렸습니다.' '봉투 안에 들어 있던 건… 돈이 아니었습니다.'
- 뻔한 '고생 끝에 성공' 흐름 금지.

아래 JSON 하나만 출력하세요. 다른 말은 쓰지 마세요.
{{
 "core": "이야기 핵심 한 줄 — 예) 사장 대신 주방을 맡았다며 큰소리치던 실장이 '나 없으면 한 달도 못 버틴다'며 나가지만, 조용히 일하던 막내가 사실 그 맛을 만든 사람이라 다음 날 식당이 오히려 더 잘된다",
 "title_options": ["제목 후보 3개 — 궁금해서 누르게. 다양성 카드가 있으면 그 '제목 형식'을 따르고, 없으면 대사 인용·질문형·숫자형 등을 섞는다 (범인·경찰·사기·죽음 같은 범죄·사건 말 금지)"],
 "description": "유튜브 설명 4~6줄 (줄바꿈은 \\n). 마지막 줄은 '※ 이 영상은 창작 드라마이며 등장인물과 사건은 모두 가상입니다.'",
 "tags": "쉼표로 구분한 태그 한 줄 (15개 안팎)",
 "pinned_comment": "고정 댓글 한 줄 (시청자 경험을 묻는 질문)",
 "thumbnail": ["윗줄 8자 이내(상황)", "핵심 한마디 6~8자(가장 궁금한 대사·반전)", ""],
 "music_mood": "배경음악 분위기 한 줄",
 "cast": "인물 고정표(한국어, 사람마다 한 줄, ' / '로 구분): 역할=나이·머리(길이·가르마·묶음·색)·얼굴 표시 한 가지(안경·점·보조개 등)·옷(종류+정확한 한 가지 색, 무늬 없음) — 예) 며느리=30대·어깨 아래 긴 생머리 낮게 하나로 묶음·오른쪽 눈 밑 작은 점·노란 니트 / 시어머니=60대·짧은 회색 파마·금테 안경·진분홍 카디건. 모든 그림·영상에서 이 모습 그대로",
 "characters": "등장인물 외모 설명(cast와 똑같은 내용을 영어로, 사람마다 머리 모양·얼굴 표시·옷 종류와 정확한 색까지)(영어, 모든 장면에서 같은 사람으로 보이게): 이름·나이·머리·옷 (실제 나이보다 5~10살 젊어 보이게, 깔끔하고 단정하게, 깨끗한 옷 — 옷은 인물마다 서로 겹치지 않는 또렷하고 선명한 한 가지 대표 색(예: 엄마 진분홍 카디건, 아들 쨍한 파란 셔츠, 며느리 노란 니트, 사장님 초록 앞치마; 회색·베이지·검정 같은 흐린 색 금지)을 정해 끝까지 같은 옷)",
 "voices": "인물별 고정 목소리(영어, 대사 영상마다 똑같이 붙여서 같은 목소리가 나게): 사람마다 나이·높낮이·빠르기·말투 — 예) the mother-in-law: calm, low-pitched, slightly husky voice of a woman in her late 60s, slow and warm; the daughter-in-law: soft mid-pitched voice of a woman in her 30s, gentle and polite",
 "setting": "고정 배경(영어, 이야기 전체 장소는 1~2곳만 — 장면마다 다른 방·다른 집으로 바뀌지 않게): 예) the same bright modern hanok-style living room with paper lattice sliding doors, a long low wooden table, warm daylight",
 "props": "이야기의 열쇠 물건(영어, 장면마다 모양·색·크기가 똑같이 보이게 아주 구체적으로; 없으면 빈칸): 예) an old palm-sized off-white ceramic rice bowl with one dark crack line on the rim and faint brown stains",
 "opening": [
  {{"line": "첫 장면 대사(8초 영상, 22~32자, 갈등이 바로 터지는 말 — 주고받으면 먼저 말하는 사람 몫)", "line2": "(선택) 상대가 받아치는 말", "speaker2": "", "speaker2_en": "", "speaker": "누가 누구에게", "speaker_en": "English: ONLY the person who speaks — role + look, NO name (e.g. the new team leader, man in his 30s, grey suit)", "acting": "감정 강도·말투·몸동작 한 줄(평범한 말투 금지)", "acting_en": "same in English", "visual": "영어 드라마 장면: 말하는 사람 얼굴을 아주 가깝게(얼굴이 화면을 거의 채움, 눈동자까지 또렷)"}}
 ],
 "chapters": [
  {{"title": "장 제목(짧게)", "cuts": [
    {{"kind": "image", "narration": "나레이션 200~260자. 인물 대사를 “둥근 따옴표”로 2~4번 넣어 드라마처럼(곧은 따옴표는 절대 쓰지 말 것)", "visual": "영어: 나레이션 앞부분 내용에 맞는 드라마 화면", "shots": ["영어: 나레이션 가운데에 맞는 화면(반응 얼굴·분위기)", "영어: 나레이션 끝부분에 맞는 화면"]}}
  ]}}
 ]
}}
opening은 영상 맨 앞 '대사 영상' {nopen}개(각 8초, 22~32자, 주고받기 가능) — 이야기의 가장 강렬한 갈등 순간을 먼저 보여 주고, 1장 나레이션이 '모든 일은 그날 아침부터 시작됐습니다'처럼 이어받게.
chapters는 {nchap}개, 전체 cuts는 {ncuts}개 안팎(장마다 비슷하게). 장마다 컷 가운데 정확히 {nvid}개는 kind "video"(8초 대사 영상)로, 나머지는 kind "image"로 쓰세요.
video 컷은 그 장에서 감정이 가장 터지는 순간(말다툼이 폭발하는 말, 진실을 말하는 말, 장 끝 절벽 직전의 한마디)에 넣고, 한 장 안에서 두 video 컷이 붙어 있지 않게 떨어뜨리세요.
video 컷 형식: {{"kind": "video", "line": "대사 22~32자(띄어쓰기 포함, 따옴표 없이)", "line2": "(선택) 받아치는 말", "speaker": "누가 누구에게", "speaker_en": "English: ONLY the speaker — role + look, NO name", "speaker2": "", "speaker2_en": "", "acting": "감정 강도·말투·몸동작 한 줄(평범한 말투 금지)", "acting_en": "same in English", "visual": "영어: 말하는 사람 얼굴 아주 가까운 클로즈업 + 표정·몸짓 — 배경은 setting에 적은 그 장소 그대로"}}
video 컷의 대사는 바로 앞뒤 image 컷 나레이션과 자연스럽게 이어져야 합니다(같은 말을 나레이션에서 되풀이하지 말 것). 그림은 그 순간 이야기에 딱 맞는 장면으로.
image 컷 나레이션은 200~260자를 꼭 지켜 전체 길이를 맞추세요(전체 나레이션 합계 = 목표 분 × 약 390자).
[인물·연기 원칙] 등장인물은 될 수 있으면 최소로 — 이야기 전체에 2명(많아야 3명), 한 장면에는 한 사람 위주. 대사(video) 컷 visual에는 아주 가까운 클로즈업과 함께 세밀한 표정 연기(눈썹·눈빛·입꼬리가 감정에 따라 바뀜)와 큰 몸짓(손바닥을 펴 보이기, 몸을 앞으로 기울이기, 놀라 손으로 입 가리기, 손가락으로 짚어 보이기 등)을 영어로 구체적으로 적으세요. 대사(video) 컷은 말하는 사람 얼굴 클로즈업, 나레이션(image) 컷은 나레이션 내용에 딱 맞는 상대방의 반응이나 그 순간의 분위기(음식·물건·자리) — 엉뚱한 장면 금지. visual은 영화처럼 멀고 웅장한 화면이 아니라 '한국 TV 드라마' 화면처럼: 인물 중심, 대화하는 두 사람(투샷), 어깨 너머로 상대 얼굴(오버숄더), 말 듣는 사람의 반응 클로즈업, 열쇠 물건·그 장소 소품 클로즈업. 멀리서 찍은 장면·풍경만 있는 장면 금지. [볼거리 원칙] 모든 그림에는 눈이 가는 볼거리가 하나 있어야 합니다: 감정이 터진 얼굴(눈물 고인 눈, 깜짝 놀란 눈, 떨리는 입술, 활짝 웃는 얼굴, 굳은 표정) 또는 이야기의 열쇠가 되는 물건·음식의 아주 가까운 클로즈업(그 이야기의 열쇠 물건을 손에 꼭 쥔 모습 등 — 예시를 그대로 따라 쓰지 말고 이번 이야기 물건으로). 무표정하게 앉아 있는 사람, 사람 없는 빈 가게·부엌, 손님이 여럿 보이는 가게 전경은 쓰지 마세요. visual에 그 순간의 표정을 꼭 영어로 적으세요(e.g. eyes welling with tears, stunned wide eyes).
대사(line)와 visual에는 돈·병원·내놔 같은 격한 말 대신 부드러운 말을 쓰세요. 컷마다 visual은 서로 달라야 합니다.
{image_rules}
[대사 영상 박진감] 대사 영상(opening·video 컷)은 이야기에서 가장 뜨거운 순간만 — 담담한 설명·인사·평범한 대화는 대사 영상으로 쓰지 말고 나레이션으로. acting에는 감정이 어떻게 터지는지(참다가 폭발, 떨리다 울컥, 차갑게 낮게 깔기, 비웃다 얼어붙기)와 큰 몸동작을 꼭 적으세요. 대사 자체도 짧고 날카로운 말 + 반전 한마디로."""


def _write_long(cfg, channel, analysis, topic, ref_rule=None, keep_len=False):
    prompt = LONG_SCRIPT_PROMPT.format(
        name=channel["name"], rules="\n".join("- " + r for r in channel["rules"]),
        ref_rule=ref_rule or REF_NORMAL_LONG,
        analysis=analysis or "(분석 없음)", topic=topic or "(자유 주제)",
        ncuts=channel["cuts"], nchap=channel.get("chapters", 5), nopen=int(channel.get("opening_videos", 3)),
        nvid=int(channel.get("chapter_videos", 2)), image_rules=IMAGE_RULES_KO)
    if channel.get("explainer"):   # 해설형: 드라마 작법 대신 정보 해설 — 가상 인물·반전 없이, 넣은 대본은 그대로
        prompt = ("[가장 먼저 — 이 영상은 드라마가 아닌 정보 해설 영상입니다] 아래 글의 드라마·반전·인물 지시는 무시하고, [채널 규칙]과 주제·메모의 대본을 따르세요. "
                  "대본이 있으면 문장을 그대로 쓰고 컷만 나눠 visual을 붙이세요. characters와 core는 짧게 적어도 됩니다.\n\n") + prompt
    data = _json_from(_claude(cfg, prompt, max_tokens=min(64000, int(channel['cuts']) * 450 + 3000)))
    if not data.get("chapters"):   # 본문(그림 컷)이 빠지고 첫 대사 영상만 온 경우 — 한 번 더
        data = _json_from(_claude(cfg, prompt + "\n\n(중요: opening 뒤에 chapters와 그 안의 그림 컷(cuts)까지 끝까지 완성해서, 설명 없이 JSON 하나만 출력하세요.)", max_tokens=64000))
    if not data.get("chapters"):
        raise RuntimeError("이야기 본문(그림 컷)을 받지 못했어요. 잠시 뒤 다시 눌러 주세요.")
    # ---- 길이 맞추기: 목표 분량보다 짧으면 장마다 늘려 쓰기 (동시에 여러 장) ----
    minutes = float(channel.get("minutes") or channel["cuts"] * 28 / 60)
    target_chars = int(minutes * 60 * 6.5)          # 나레이션 1초 ≈ 6.5자(띄어쓰기 포함)
    chs = data.get("chapters", [])
    have = sum(len(c.get("narration", "")) for chp in chs for c in chp.get("cuts", []))
    if chs and have < target_chars * 0.85 and not keep_len and not channel.get("explainer"):   # 해설형은 드라마식 늘리기 안 함   # 따라 만들기 + 원본 길이 그대로면 늘리지 않음
        per = target_chars // len(chs)
        outline = " / ".join(f"{i + 1}장 {c_.get('title','')}" for i, c_ in enumerate(chs))
        from concurrent.futures import ThreadPoolExecutor

        def grow(idx):
            chp = chs[idx]
            vids = [c for c in chp.get("cuts", []) if c.get("kind") == "video"]
            cur = "\n".join(c.get("narration", "") or ("[대사 영상] " + c.get("line", "")) for c in chp.get("cuts", []))
            need_cuts = max(len(chp.get("cuts", [])), round(per / 220))
            pr = (f"아래는 오디오 드라마 롱폼의 {idx + 1}장 '{chp.get('title','')}'입니다. 전체 장 흐름: {outline}\n"
                  f"등장인물: {data.get('characters','')}\n[채널 규칙]\n" + "\n".join("- " + r for r in channel["rules"]) +
                  f"\n\n지금 이 장은 너무 짧습니다(약 {len(cur)}자). 줄거리·반전·장 끝의 절벽 끝 마무리는 그대로 두고, "
                  f"인물끼리 주고받는 대사(“둥근 따옴표”)·작은 사건·복선·감정 묘사를 더해 나레이션 합계 약 {per}자, "
                  f"컷 {need_cuts}개 안팎으로 늘려 다시 써 주세요. 컷마다 나레이션 200~260자. '[대사 영상]' 줄은 따로 영상으로 들어가니 그 대사를 나레이션에서 되풀이하지 말고 그 앞뒤 흐름만 이어 주세요.\n\n[지금 내용]\n{cur}\n\n"
                  '아래 JSON 하나만: {"cuts": [{"kind": "image", "narration": "...", "visual": "영어: 나레이션 앞부분에 맞는 화면(인물은 이름 대신 역할+외모)", '
                  '"shots": ["영어: 가운데", "영어: 끝부분"]}]}')
            try:
                out = _json_from(_claude(cfg, pr, max_tokens=min(32000, need_cuts * 500 + 2000)))
                new_cuts = [c for c in out.get("cuts", []) if c.get("kind", "image") == "image"]
                if len("".join(c.get("narration", "") for c in new_cuts)) > len(cur):
                    # 원래 있던 대사 영상 컷은 비슷한 위치에 다시 끼워 넣음 (늘려 쓰면서 빠지지 않게)
                    old_n = max(1, len(chp.get("cuts", [])))
                    for v in vids:
                        pos = round(chp["cuts"].index(v) / old_n * len(new_cuts))
                        new_cuts.insert(min(pos, len(new_cuts)), v)
                    chp["cuts"] = new_cuts
            except Exception:
                pass

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(grow, range(len(chs))))

    cuts, n = [], 0
    for o in data.get("opening", [])[:int(channel.get("opening_videos", 3))]:
        n += 1
        cuts.append({"no": n, "kind": "video", "chapter": "", "line": o.get("line", ""), "speaker": o.get("speaker", ""),
                     "speaker_en": o.get("speaker_en", ""), "line2": o.get("line2", ""), "speaker2": o.get("speaker2", ""),
                     "speaker2_en": o.get("speaker2_en", ""), "acting": o.get("acting", ""), "acting_en": o.get("acting_en", ""),
                     "narration": "", "visual": o.get("visual", "")})
    first_chapter = True
    for ch in data.get("chapters", []):
        for i, c in enumerate(ch.get("cuts", [])):
            n += 1
            kind = "video" if c.get("kind") == "video" and c.get("line") else "image"   # 구간마다 대사 영상 몇 컷 + 나머지 그림
            cuts.append({"no": n, "kind": kind, "chapter": ch.get("title", "") if i == 0 else "",
                         "line": c.get("line", "") if kind == "video" else "",
                         "speaker": c.get("speaker", "") if kind == "video" else "",
                         "speaker_en": c.get("speaker_en", "") if kind == "video" else "",
                         "line2": c.get("line2", "") if kind == "video" else "",
                         "speaker2": c.get("speaker2", "") if kind == "video" else "",
                         "speaker2_en": c.get("speaker2_en", "") if kind == "video" else "",
                         "acting": c.get("acting", "") if kind == "video" else "",
                         "acting_en": c.get("acting_en", "") if kind == "video" else "",
                         "narration": c.get("narration", "") if kind == "image" else "",
                         "visual": c.get("visual", ""), "shots": c.get("shots", []) if kind == "image" else []})
    data["cuts"] = cuts
    data.pop("chapters", None)
    data.pop("opening", None)
    if channel.get("cta", True):
        add_cta(data)
    return data


CTA_MID = "구독과 좋아요 부탁드려요."
CTA_END = "구독과 좋아요 부탁드려요."



# ---------------- 대사 영상 연출 (박진감) ----------------
# 말투가 평범하게 나오는 문제: 대본에 'acting'(감정·말투·몸동작·카메라)이 없으면 컷 번호로 돌려 가며 기본 연출을 붙임
CAMERA_MOVES = [
    ("카메라가 말하는 사람 얼굴로 천천히 밀고 들어감(푸시인), 마지막 단어에서 눈 가까이", "slow dramatic push-in toward the speaker's face, ending on the eyes at the last word"),
    ("손에 든 카메라처럼 살짝 흔들리며 긴장감, 말하는 사람을 바짝 따라감", "subtle handheld shake for tension, camera tightly following the speaker"),
    ("상대 어깨 너머 흐린 앞모습에서 말하는 사람 얼굴로 초점이 옮겨 감(랙 포커스)", "rack focus from the blurred listener's shoulder in the foreground to the speaker's face"),
    ("약간 낮은 각도에서 올려다보며 말하는 사람이 압도하는 느낌", "slightly low angle looking up at the speaker, dominant and intense"),
    ("말이 끝나는 순간 듣는 사람의 굳은 얼굴로 카메라가 빠르게 옮겨 감", "on the final word the camera quickly pans to the listener's frozen, shocked face"),
    ("얼굴 아주 가까이 고정, 배경은 흐리고 인물 뒤로 역광이 살짝 번져 긴장감", "locked extreme close-up, background blurred, slight rim light behind the speaker for tension"),
]
ACTION_BEATS = [
    ("말하다 벌떡 일어섬", "stands up abruptly mid-sentence"),
    ("서류(또는 열쇠 물건)를 탁자 위에 탁 내려놓음", "puts the paper (or key object) down on the table with a sharp tap"),
    ("고개를 홱 돌려 상대를 똑바로 봄", "snaps head around to look the other person straight in the eye"),
    ("한 걸음 다가서며 목소리를 낮춤", "steps closer and lowers the voice"),
    ("떨리는 손으로 물건을 내밀며 울컥함", "holds out the object with trembling hands, choking up"),
    ("말을 멈추고 숨을 몰아쉰 뒤 마지막 말을 또박또박", "pauses, takes a sharp breath, then says the last words slowly and clearly"),
]
DELIVERY_KO = ("말투는 평범한 대화가 아니라 드라마 클라이맥스처럼 감정을 싣고 핵심 단어에 힘을 주되, 한 글자 한 글자 또박또박 또렷하게(빨리 몰아치거나 뭉개지 않게), "
               "한 사람씩 말하고 말이 겹치지 않게, 배경음악·효과음 없이. 듣는 사람은 카메라 앞 어깨 너머로 마주 보며 굳거나 눈이 커지는 등 바로 반응.")
DELIVERY_EN = ("Delivery like a TV drama climax, not a calm chat: strong emotion and stress on key words, but EVERY WORD CLEARLY ARTICULATED at a normal pace "
               "(never rushed or mumbled), one speaker at a time with no overlapping voices, no background music or sound effects; "
               "the listener is in the foreground (over-the-shoulder, facing the speaker) and visibly reacts (freezes, eyes widen).")


def solo_flow(c, seconds=10, ja=False, ratio="vertical 9:16"):
    """오늘이 선녀 1인 쇼츠용 아주 짧은 플로우(옴니) 문구 — 기준(시작) 그림이 인물·옷·배경을 다 담고 있으니
    길게 쓰면 정책 거절이 잦음. 대사·연기·지킬 것 3가지만."""
    line = (c.get("line") or "").strip()
    own_ko = (c.get("acting") or "").strip()
    own_en = (c.get("acting_en") or "").strip()
    if ja:
        return (f"Continue from the attached image: the same woman talks straight to the camera. {ratio}, {seconds} seconds.\n"
                f"She says in natural Japanese, exactly once: \"{line}\"\n"
                f"Acting: {own_en or 'lively and quick, expressive eyes and eyebrows, a knowing smile at the end'}. Close-up on her face.\n"
                "Keep: same outfit, hair and background as the image the whole time. No other people. No text or subtitles.")
    return (f"첨부한 그림 속 여성이 카메라를 보며 말하는 {'세로' if '9:16' in ratio else '가로'} {seconds}초 영상.\n"
            f"대사: \"{line}\"\n"
            f"연기: {own_ko or '빠르고 생기 있게, 눈빛·눈썹이 크게 움직이고 끝에 다 안다는 듯한 미소'}. 얼굴 가까이.\n"
            "지킬 것: 옷·머리·배경은 처음부터 끝까지 그림 그대로, 다른 사람 나오지 않음, 자막 없이.")


def acting(c, en=False, solo=False):
    """대사 컷 연출 한 줄: 대본의 acting이 있으면 그것 + 카메라(컷 번호로 돌려 가며 매번 다르게).
    대본에 acting이 없을 때만 기본 몸동작을 붙임. solo=True(오늘이 선녀 1인 채널)는 물건·일어서기 없이 카메라·말투만."""
    no = int(c.get("no") or 0)
    cam = CAMERA_MOVES[no % len(CAMERA_MOVES)][1 if en else 0]
    own = (c.get("acting_en") if en else c.get("acting")) or ""
    beat = "" if (own or solo) else ACTION_BEATS[(no * 5 + 2) % len(ACTION_BEATS)][1 if en else 0]
    if solo:
        cam = CAMERA_MOVES[0][1 if en else 0] if no % 2 else CAMERA_MOVES[5][1 if en else 0]
    if solo:   # 1인 풀이: 듣는 사람 없음 — 빠르고 생기 있게, 표정 크게
        d_en = "Lively, fast-paced delivery full of expression: eyes and eyebrows move a lot, voice rises on the key point, a knowing smile at the end."
        d_ko = "말투는 빠르고 생기 있게, 핵심에서 목소리가 올라가고 눈썹·눈빛이 크게 움직이며, 끝에 다 안다는 듯한 미소."
        return f"ACTING & CAMERA: {'; '.join(x for x in (own, cam) if x)}. {d_en}" if en else f"연출: {' / '.join(x for x in (own, cam) if x)}. {d_ko}"
    if en:
        return f"ACTING & CAMERA: {'; '.join(x for x in (own, beat, cam) if x)}. {DELIVERY_EN}"
    return f"연출: {' / '.join(x for x in (own, beat, cam) if x)}. {DELIVERY_KO}"


def add_cta(data):
    """롱폼: 3분의 1 지점(궁금증 걸린 컷 뒤) + 맨 끝에 아주 짧게 '구독과 좋아요' 한 줄. 이미 들어 있으면 그대로."""
    imgs = [c for c in data.get("cuts", []) if c.get("kind") == "image" and c.get("narration")]
    if len(imgs) < 6:
        return data
    ja = lang_of(data) == "ja"
    CTA_MID, CTA_END = (JA_CTA_MID, JA_CTA_END) if ja else (globals()["CTA_MID"], globals()["CTA_END"])
    strip = lambda c: c.update(narration=c["narration"].replace(" " + CTA_MID, "").replace(" " + CTA_END, "").rstrip())
    for c in imgs:
        strip(c)
    t = len(imgs) // 3
    win = imgs[max(1, t - 3):t + 4]
    hook = next((c for c in win if c["narration"].rstrip().endswith(("?", "…", "...", "”"))), imgs[t])
    hook["narration"] = hook["narration"].rstrip() + " " + CTA_MID
    imgs[-1]["narration"] = imgs[-1]["narration"].rstrip() + " " + CTA_END
    return data


REF_NORMAL = "[참고: 잘 된 영상 분석 — 구조와 리듬만 참고하고, 인물·사연·대사는 완전히 새로 쓸 것. 비슷한 문장이 나오면 안 됨]"
REF_NORMAL_LONG = "[참고: 잘 된 영상 분석 — 구조와 리듬만 참고]"


def follow_rule(cast="", topic="", length=""):
    """'따라 만들기' — 원본 형식·흐름은 그대로, 주제(와 인물)만 바꿈"""
    return ("[따라 만들기 — 이번 대본의 가장 중요한 규칙, 다른 모든 규칙보다 우선] 아래 원본 영상을 '형식 그대로' 다시 찍는다. 바꾸는 것은 주제뿐이다.\n"
            "1) 형식 그대로: 원본의 영상 종류·화면에 나오는 사람 수·말하는 사람 수·장면 수·전체 길이를 똑같이 맞춘다. "
            "원본이 혼자 카메라 보고 말하는 영상이면 우리도 그 한 사람만 나온다 — 상대역·손님·가족 등 다른 인물을 절대 추가하지 않고, 모든 컷의 visual에 그 한 사람만 쓴다. "
            "원본이 두 사람 대화면 두 사람만. 카메라를 보고 말하는 장면은 kind \"video\"(그 사람이 말하는 대사 영상), 그림·화면 위에 목소리만 나오는 장면은 kind \"image\"(나레이션).\n"
            + (f"[길이는 이번에 따로 정함 — 1)의 '전체 길이'보다 우선] 전체 길이는 {length}로 맞춘다. 원본의 장면 순서·말의 구성·사람 수·영상/그림 비율은 그대로 두고, "
               "원본보다 길게 하면 장면마다 대사·나레이션·작은 사건을 더하거나 한 장면을 둘로 나누고, 짧게 하면 비슷한 장면을 합치거나 말을 줄인다.\n" if length else "")
            + "2) 흐름 그대로: 원본 장면 1개 = 우리 컷 1개. 장면 순서·말의 구성(후킹 → 설명 → 반전 → 마무리 등)·감정·카메라 구도를 그대로 따른다.\n"
            "3) 주제만 바꾼다: " + (f"[바꿀 주제] {topic}" if topic.strip() else "원본과 같은 형식으로 우리 채널 분야에 맞는 새 주제") + " — 원본 말의 '틀'에 새 주제 내용을 채운다. "
            "대사는 원본 문장·표현을 그대로 옮기지 말고 새 주제에 맞게 새로 쓴다(그대로 베끼면 유튜브가 재사용 콘텐츠로 수익을 막음). 얼굴·옷·장소는 새로 정한다(원본 출연자와 닮게 묘사 금지).\n"
            "4) 아래 [채널 규칙]의 컷 구성(6컷, 1·3·5컷 영상 등)·컷 수·등장인물·이야기 소재 규칙과, 화면 원칙 중 '상대'·'두 사람' 이야기는 이번에는 무시한다. 대사 길이·금지어·제목 규칙만 지킨다.\n"
            + (f"[출연자 — 원본 출연자를 이렇게 바꿔 쓸 것] {cast}\n" if cast.strip() else "")
            + "[원본 영상 장면 설계도]")



# ---------------- 말하는 언어 (한국어 / 일본어) ----------------
_KANA = re.compile(r"[\u3040-\u30ff]")


def is_ja(text):
    """히라가나·가타카나가 들어 있으면 일본어"""
    return bool(_KANA.search(text or ""))


def lang_of(data):
    """프로젝트 말하는 언어: 'ja' / 'ko' — 예전 대본은 대사 글자를 보고 판단"""
    d = data or {}
    if d.get("lang"):
        return d["lang"]
    txt = " ".join((c.get("line") or "") + (c.get("narration") or "") for c in d.get("cuts", []))
    return "ja" if is_ja(txt) else "ko"


_HANGUL = re.compile(r"[가-힣]")


def is_ko(text):
    """한글은 있는데 일본 글자(가나)가 없으면 한국어로 남은 글"""
    t = text if isinstance(text, str) else " ".join(x for x in (text or []) if isinstance(x, str))
    return bool(_HANGUL.search(t or "")) and not is_ja(t)


def has_ko_line(text):
    """여러 줄 글(설명·고정 댓글) 가운데 한국어로만 된 줄이 하나라도 있으면 True
    (설명 끝에 일본어 안내 한 줄이 붙어 있어도 본문이 한국어면 잡아냄)"""
    if not isinstance(text, str):
        return is_ko(text)
    return any(is_ko(l) for l in text.splitlines() if l.strip())


def korean_left(data):
    """일본어 영상인데 한국어로 남은 칸 수 (대사·나레이션·제목·설명·썸네일)"""
    n = sum(1 for c in (data or {}).get("cuts", []) for k in ("line", "line2", "narration") if is_ko(c.get(k)))
    n += sum(1 for k in ("title_options", "title", "thumbnail") if is_ko((data or {}).get(k)))
    n += sum(1 for k in ("description", "pinned_comment") if has_ko_line((data or {}).get(k)))
    return n


LANG_EN = {"ko": "Korean", "ja": "Japanese"}
JA_CTA_MID = "続きが気になる方は、チャンネル登録をお願いします。"
JA_CTA_END = "最後まで見てくださって、ありがとうございました。チャンネル登録といいねで応援してくださいね。"
LANG_KO = {"ko": "한국어", "ja": "일본어"}

JA_RULE = ("[일본어 영상 — 위의 모든 규칙보다 우선] 시청자가 듣고 보는 글 — 대사(line·line2), 나레이션(narration), 제목(title_options), 설명(description), "
           "고정 댓글(pinned_comment), 썸네일 문구(thumbnail) — 은 모두 일본 사람이 실제로 쓰는 자연스러운 일본어로 쓴다(번역투 금지, 친근한 です・ます체, 짧은 문장). "
           "컷마다 line_ko·line2_ko·narration_ko 칸을 추가해 그 일본어의 한국어 뜻을 적는다(대표님 확인용 — 화면·목소리에는 안 씀). "
           "글자 수: 8초 대사 컷은 일본어 26~36자(빠른 말투 채널은 최대 40자) — 위의 한국어 글자 수 기준 대신 이것을 따른다. 나레이션은 위 기준 글자 수의 약 80%. "
           "'숫자는 한글로' 같은 한국어 표기 규칙은 무시하고, 숫자는 2027年·3つ처럼 일본식으로. "
           "띠는 일본식 이름으로(ね・うし・とら・うさぎ・たつ・へび・うま・ひつじ・さる・とり・いぬ・いのしし — 일본은 돼지띠 대신 いのしし年). "
           "사주는 '韓国式サジュ（四柱推命）', 오늘이 선녀는 'オヌリ仙女'로 부른다. 등장인물·장소가 한국이면 이름·장소는 한국 그대로 두고 말만 일본어로. "
           "visual·speaker_en·characters·voices·setting·props 같은 영어 칸은 그대로 영어로 쓰고, voices에는 사람마다 'speaks natural fluent Japanese'를 넣는다. "
           "tags는 일본어 해시태그용 단어로(쉼표 구분, 15개 안팎: 韓国占い, 四柱推命, サジュ, 占い 등 주제에 맞게). "
           "대사에 '사진 한 장으로 관상·얼굴을 판정한다'는 말은 넣지 않는다(영상 도구가 거절함) — 마무리는 'もっと詳しく知りたい方は、プロフィールのリンクからどうぞ。'처럼 짧게.")

JA_ONEULI_END = ("[마지막 멘트 — 일본어 영상, 위 규칙보다 우선] 마지막 컷은 '사주자판기'·사이트 주소를 말하지 않고 "
                 "'生年月日だけで見る韓国式サジュ、無料鑑定はプロフィールのリンクから。'처럼 프로필 링크의 무료 감정으로 안내하며 끝낸다. "
                 "관상 주제면 '写真1枚で見る韓国式AI観相は、プロフィールのリンクから。'로 끝낸다.")

def write_script(cfg, channel, analysis="", topic="", follow=False, cast="", length=""):
    from . import variety
    t_ = (topic or "").strip()
    own_story = t_.startswith("[원본 대본") or len(t_) >= 300   # 대표님이 대본·줄거리를 넣었으면 그 이야기를 그대로 — 다양성 카드 안 씀
    card, card_text = (None, "") if own_story else variety.make_card(channel, follow=bool(follow and analysis))
    if card_text:   # 매번 비슷한 이야기가 되지 않게: 프로그램이 뽑은 조건 + 최근 이야기 목록을 주제 뒤에 붙임
        topic = ((topic or "(자유 주제)").strip() + "\n\n" + card_text)
    data = _write_script(cfg, channel, analysis, topic, follow, cast, length)
    if card and isinstance(data, dict):
        data["variety"] = card
    if isinstance(data, dict) and channel.get("lang") == "ja":
        data["lang"] = "ja"
        data = ensure_ja(cfg, data)
    return clean_upload(data)


def ensure_ja(cfg, data):
    """일본어 영상인데 대사·나레이션·제목이 한국어로 남은 칸이 있으면 그 칸만 일본어로 옮김
    (AI가 앞 컷만 일본어로 쓰고 뒤는 한국어로 쓰는 일이 있음 → 플로우가 한국어로 말해 버림)"""
    try:
        if korean_left(data):
            data = translate_script_ja(cfg, data, only_korean=True)
            if korean_left(data):   # 한 번 더
                data = translate_script_ja(cfg, data, only_korean=True)
    except Exception:
        pass
    return data


def _write_script(cfg, channel, analysis="", topic="", follow=False, cast="", length=""):
    if channel.get("format") == "longform":
        data = _write_long(cfg, channel, analysis, topic, ref_rule=follow_rule(cast, topic, length) if follow and analysis else REF_NORMAL_LONG,
                           keep_len=bool(follow and analysis and not length))
        if not (follow and analysis):
            data = long_story_check(cfg, channel, analysis, topic, data)
    else:
        if follow and analysis:   # 따라 만들기: 이번 길이·올영상 구성 규칙은 빼고 원본 형식을 따름
            channel = dict(channel, rules=[r for r in channel["rules"] if not r.startswith(("[올영상 구성", "[이번 길이"))])
        prompt = SCRIPT_PROMPT.format(
            name=channel["name"], rules="\n".join("- " + r for r in channel["rules"]),
            ref_rule=follow_rule(cast, topic, length) if follow and analysis else REF_NORMAL,
            analysis=analysis or "(분석 없음)", topic=topic or "(자유 주제)", ncuts=channel["cuts"])
        if follow and analysis:
            sec_ = int(re.sub(r"\D", "", length) or 0) if length else 0
            prompt = prompt.replace(f"cuts는 정확히 {channel['cuts']}개, 규칙의 컷 구성을 따르세요.",
                                    "cuts 개수와 컷 종류(video/image)는 원본 장면 설계도의 장면 수·형식과 똑같이 맞추세요(최대 24개). 정해진 컷 구성은 무시. 단, kind \"video\"(대사 영상)는 최대 7컷 — 넘으면 가장 중요한 7장면만 영상, 나머지는 image(나레이션)."
                                    if not sec_ else
                                    f"컷 종류(video/image)의 순서·비율은 원본 장면 설계도를 따르되, 전체 길이를 약 {sec_}초로 맞추세요 — 대사 영상 1컷 = 8초, "
                                    f"나레이션은 1초에 약 5자. 그래서 cuts는 대략 {max(4, round(sec_ / 9))}개 안팎(최대 24개). 단, kind \"video\"(대사 영상)는 최대 7컷 — 나머지는 image(나레이션). 정해진 컷 구성은 무시.")
        try:
            data = _json_from(_claude(cfg, prompt, max_tokens=16000))
        except Exception:
            data = _json_from(_claude(cfg, prompt + "\n\n(중요: 설명 없이 JSON 하나만, 끝까지 완성해서 출력하세요.)", max_tokens=16000))
        # 올영상: 컷이 모자라면(결말이 잘리면) 한 번 더 — 모자란 만큼 결말까지 이어 쓰기
        if any("[올영상 구성" in r for r in channel["rules"]) and len(data.get("cuts", [])) < int(channel["cuts"]) - 1:
            try:
                have = data.get("cuts", [])
                need = int(channel["cuts"]) - len(have)
                cont = _json_from(_claude(cfg, "아래는 대사로만 이어지는 쇼츠 드라마 대본입니다. 컷이 모자라 결말이 빠졌어요.\n"
                    + "\n".join(f"{c.get('no')}. {c.get('speaker','')}: {c.get('line','')}" for c in have)
                    + f"\n\n등장인물: {data.get('characters','')}\n이어서 {need}컷을 더 써서 결말을 완성하세요: 숨은 이유가 드러나는 결정적 한마디 → 상대의 감정 반응 → 열쇠 물건·음식이 다시 나오며 바뀐 모습 → 여운 있는 마무리 한마디. "
                    + "앞 컷과 같은 형식(kind \"video\", speaker, speaker_en, line 22~32자(8초, 주고받으면 line2·speaker2·speaker2_en도), visual 영어)으로, 아래 JSON 하나만: {\"cuts\": [...]}", max_tokens=4000))
                for c in cont.get("cuts", [])[:need]:
                    c["kind"] = "video"; c["no"] = len(have) + 1; have.append(c)
                data["cuts"] = have
            except Exception:
                pass
    if channel.get("format") != "longform" and not (follow and analysis):
        data = story_check(cfg, channel, prompt, data)
    up = channel.get("upload", {})
    if up.get("description_tail") and up["description_tail"] not in data.get("description", ""):
        data["description"] = data.get("description", "").rstrip() + "\n" + up["description_tail"]
    if up.get("base_tags"):
        have = [t.strip() for t in data.get("tags", "").split(",") if t.strip()]
        for t in up["base_tags"].split(","):
            if t not in have:
                have.append(t)
        data["tags"] = ",".join(have)
    data["format"] = channel.get("format", "shorts")
    if channel.get("video_seconds"):
        data["video_seconds"] = int(channel["video_seconds"])
    if data["format"] != "longform" and not channel.get("fixed_cuts"):
        data = cap_videos(data)
    data = fix_short_lines(cfg, data)
    # 플로우가 거부하는 격한 단어를 대사·장면 묘사에서 부드럽게 (나레이션은 그대로)
    from .soften import soften, has_bad_title
    # 제목·썸네일에 범죄·사건 말(범인·경찰·사기·죽음…)이 있으면 유튜브가 추천을 줄여서, 궁금증 말로 다시 쓰기
    try:
        bad = [t for t in data.get("title_options", []) + data.get("thumbnail", []) + [data.get("title", "")] if has_bad_title(t)]
        if bad:
            fix = _json_from(_claude(cfg, "유튜브 쇼츠 제목·썸네일 문구입니다. 범인·경찰·신고·고소·사기·도둑·죽음·불륜 같은 범죄·사건 말이 있으면 "
                "유튜브가 선정적·낚시성으로 보고 추천을 줄입니다. 그런 말을 빼고 '비밀·숨긴 이유·몰랐던 진실·그날·정체' 같은 말로 궁금증은 살려서, "
                "길이는 비슷하게 자연스럽게 고쳐 주세요. 문제없는 문구는 그대로 두세요.\n"
                + json.dumps({"title_options": data.get("title_options", []), "thumbnail": data.get("thumbnail", []), "title": data.get("title", "")}, ensure_ascii=False)
                + "\n같은 모양의 JSON 하나만 출력하세요.", max_tokens=1500))
            for k in ("title_options", "thumbnail", "title"):
                if fix.get(k):
                    data[k] = fix[k]
    except Exception:
        pass
    for c in data.get("cuts", []):
        c["line"] = soften(c.get("line", ""))
        if c.get("line2"):
            c["line2"] = soften(c["line2"])
        c["visual"] = soften(c.get("visual", ""))
        c["shots"] = [soften(x) for x in (c.get("shots") or [])][:2]
    return data


def story_check(cfg, channel, prompt, data):
    """다 쓴 쇼츠 대본을 시청자 눈으로 점검: 한 줄로 이해되나, 반전이 하나인가 — 아니면 한 번 다시 쓰기"""
    try:
        cuts = data.get("cuts", [])
        text = "\n".join(f"{c.get('no')}. " + (f"[대사] {c.get('speaker','')}: {c.get('line','')} {c.get('line2','')}" if c.get("kind") == "video"
                          else f"[나레이션] {c.get('narration','')}") for c in cuts)
        chk = _json_from(_claude(cfg, "아래는 50초짜리 쇼츠 드라마 대본입니다. 처음 보는 시청자 입장에서 냉정하게 점검하세요.\n"
            f"핵심 한 줄(작가가 적은 것): {data.get('core','(없음)')}\n\n{text}\n\n"
            "1) 다 보고 나서 '아, 그런 이야기구나' 하고 이야기를 한 문장으로 말할 수 있나? 2) 반전(상황이 뒤집히는 순간)이 딱 하나인가? "
            "3) 반전의 진짜 이유를 인물이 대사로 말하나? 4) 무엇을 위한 건지 설명이 필요한 장치(몰래 꾸민 시험·계획 등)나 이야기와 상관없는 사건·인물이 있나?\n"
            '아래 JSON 하나만: {"summary": "시청자가 이해한 이야기 한 문장", "twists": 반전 개수(숫자), "ok": true 또는 false, "problem": "고칠 점(ok면 빈칸)"}', max_tokens=800))
        data["story_check"] = chk
        if chk.get("ok") is False or (isinstance(chk.get("twists"), int) and chk["twists"] > 1):
            fix = prompt + ("\n\n[다시 쓰기 — 처음 쓴 대본을 시청자 입장에서 점검했더니 이런 문제가 있었습니다]\n"
                + f"시청자가 이해한 이야기: {chk.get('summary','')}\n반전 개수: {chk.get('twists','')}\n문제: {chk.get('problem','')}\n"
                + "핵심 한 줄(core)을 먼저 분명히 정하고, 반전은 딱 하나, 진짜 이유는 인물 대사로 말하게, 핵심과 상관없는 사건·장치는 빼서 처음부터 다시 쓰세요. JSON 하나만.")
            again = _json_from(_claude(cfg, fix, max_tokens=16000))
            if again.get("cuts") and len(again["cuts"]) >= len(cuts) - 1:
                again["story_check"] = dict(chk, rewritten=True)
                return again
    except Exception:
        pass
    return data


def long_story_check(cfg, channel, analysis, topic, data):
    """롱폼 대본을 시청자 눈으로 점검 — 한 줄로 이해되나, 큰 반전이 하나인가. 아니면 문제점을 짚어 한 번 다시 쓰기"""
    if channel.get("explainer"):   # 해설형(정보) 롱폼은 반전 점검 안 함
        return data
    try:
        parts = []
        for c in data.get("cuts", []):   # _write_long 결과는 장(chapter)이 컷 목록으로 펼쳐져 있음
            if c.get("chapter"):
                parts.append(f"\n[장: {c['chapter']}]")
            parts.append(("[대사] " + c.get("line", "") + " " + c.get("line2", "")) if c.get("kind") == "video" else c.get("narration", ""))
        text = "\n".join(parts)[:24000]
        chk = _json_from(_claude(cfg, "아래는 유튜브 롱폼 오디오 드라마 대본입니다. 처음 보는 시청자 입장에서 냉정하게 점검하세요.\n"
            f"핵심 한 줄(작가가 적은 것): {data.get('core','(없음)')}\n\n{text}\n\n"
            "1) 다 보고 나서 '아, 그런 이야기구나' 하고 한 문장으로 말할 수 있나? 2) 시청자가 처음부터 무엇을 기다리며 보는지 분명한가(누가 몰리고 무엇이 뒤집힐지)? "
            "3) 큰 반전이 마지막에 딱 하나인가(중간에 반전이 여러 번 나와 중심이 흐려지지 않나)? 4) 핵심과 상관없는 인물·사건·비밀이 있나?\n"
            '아래 JSON 하나만: {"summary": "시청자가 이해한 이야기 한 문장", "twists": 큰 반전 개수(숫자), "ok": true 또는 false, "problem": "고칠 점(ok면 빈칸)"}', max_tokens=900))
        data["story_check"] = chk
        if chk.get("ok") is False or (isinstance(chk.get("twists"), int) and chk["twists"] > 1):
            note = ("\n\n[다시 쓰기 — 처음 쓴 대본을 시청자 입장에서 점검했더니 이런 문제가 있었습니다]\n"
                    f"시청자가 이해한 이야기: {chk.get('summary','')}\n큰 반전 개수: {chk.get('twists','')}\n문제: {chk.get('problem','')}\n"
                    "core(핵심 한 줄)를 먼저 분명히 정하고, 큰 반전은 마지막에 하나만, 가운데는 위기만 커지게, 핵심과 상관없는 인물·사건·비밀은 빼서 처음부터 다시 쓰세요.")
            again = _write_long(cfg, channel, analysis, (topic or "(자유 주제)") + note)
            if again.get("cuts"):
                again["story_check"] = dict(chk, rewritten=True)
                return again
    except Exception:
        pass
    return data


MAX_SHORT_VIDEOS = 7   # 쇼츠 대사 영상(플로우)은 최대 7컷


def cap_videos(data, mx=MAX_SHORT_VIDEOS):
    """쇼츠 대사 영상 컷이 mx개를 넘으면, 첫 컷·마지막 컷을 포함해 고르게 mx개만 남기고 나머지는 그림 + 나레이션으로 바꿈"""
    cuts = data.get("cuts", [])
    vids = [i for i, c in enumerate(cuts) if c.get("kind") == "video"]
    if len(vids) <= mx:
        return data
    keep = {vids[round(k * (len(vids) - 1) / (mx - 1))] for k in range(mx)}
    for i in vids:
        if i in keep:
            continue
        c = cuts[i]
        said = f"“{c.get('line','')}”"
        if c.get("line2"):
            said += f" “{c['line2']}”"
        c["kind"] = "image"; c["narration"] = said
        for k in ("line", "line2", "speaker2", "speaker2_en"):
            c[k] = ""
    data["cuts"] = cuts
    return data


NARR_CPS = 5.0   # 나레이션 목소리는 1초에 약 5자 (실제 영상에서 잰 값)


def short_seconds(data):
    """대본만 보고 예상 길이(초) — 대사 영상은 영상 길이, 나레이션은 1초 ≈ 5자"""
    return sum(video_seconds_for(c.get("line")) if c.get("kind") == "video" else len(c.get("narration", "")) / NARR_CPS
               for c in data.get("cuts", []))


def trim_narration(cfg, data, target_sec):
    """쇼츠가 목표 길이를 넘으면 나레이션만 줄임 — 줄거리·반전·결말·대사는 그대로"""
    imgs = [c for c in data.get("cuts", []) if c.get("kind") == "image" and c.get("narration")]
    if not imgs:
        return data
    vid_sec = sum(video_seconds_for(c.get("line")) for c in data["cuts"] if c.get("kind") == "video")
    per = max(6, (target_sec - vid_sec) / len(imgs))
    hi = int(per * NARR_CPS)
    items = {str(c["no"]): c["narration"] for c in imgs}
    prompt = (f"아래는 쇼츠 영상의 나레이션들입니다. 영상이 너무 길어서 나레이션마다 띄어쓰기 포함 {int(hi * 0.85)}~{hi}자로 줄여야 합니다. "
              "줄거리·반전·결말·숫자·인물 이름과 말투는 그대로 두고, 꾸밈말과 되풀이만 덜어 내세요. 문장은 짧고 또렷하게. "
              "마지막 컷의 마무리 문장(구독·좋아요 등)이 있으면 그대로 남기세요.\n"
              + json.dumps(items, ensure_ascii=False) + '\nJSON 하나만: {"컷번호": "줄인 나레이션", ...}')
    out = _json_from(_claude(cfg, prompt, max_tokens=3000))
    for c in imgs:
        t = str(out.get(str(c["no"])) or "").strip()
        if t and len(t) < len(c["narration"]):
            c["narration"] = t
    return data


def long_minutes(data):
    """대본만 보고 예상 길이(분) — 나레이션 1초 ≈ 5자, 대사 영상은 영상 길이"""
    sec = 0
    for c in data.get("cuts", []):
        sec += video_seconds_for(c.get("line")) if c.get("kind") == "video" else len(c.get("narration", "")) / NARR_CPS
    return sec / 60


def expand_long(cfg, data, minutes, rules=None, log=print):
    """같은 이야기를 그대로 두고 장면을 사이사이 끼워 넣어 목표 길이로 늘림.
    원래 장면은 글 그대로 남김(이미 만든 그림이 그대로 맞게). 반환: [(옛 번호, 새 번호)]"""
    from concurrent.futures import ThreadPoolExecutor
    cuts = data.get("cuts", [])
    head = [c for c in cuts if c.get("kind") == "video"]
    groups, cur = [], None
    for c in cuts:
        if c.get("kind") == "video":
            continue
        if cur is None or c.get("chapter"):
            cur = {"title": c.get("chapter") or "1장", "cuts": []}
            groups.append(cur)
        cur["cuts"].append(c)
    if not groups:
        raise ValueError("늘릴 그림 장면이 없어요.")
    target = int(minutes * 60 * 6.5) - sum(video_seconds_for(c.get("line")) for c in head) * 6.5
    have = sum(len(c.get("narration", "")) for g in groups for c in g["cuts"])
    if have >= target * 0.95:
        raise ValueError(f"이미 약 {long_minutes(data):.0f}분이라 늘릴 필요가 없어요.")
    rules_txt = "\n".join("- " + r for r in (list(rules or []) + ([JA_RULE] if lang_of(data) == "ja" else [])))
    outline = " / ".join(g["title"] for g in groups)

    def grow(gi):
        g = groups[gi]
        have_g = sum(len(c.get("narration", "")) for c in g["cuts"])
        want = int(have_g * target / have)
        add = max(1, round((want - have_g) / 230))
        lst = "\n".join(f"[{c['no']}] {c.get('narration','')}" for c in g["cuts"])
        pr = (f"롱폼 오디오 드라마의 한 장 '{g['title']}'입니다. 전체 장: {outline}\n등장인물: {data.get('characters','')}\n"
              f"[채널 규칙]\n{rules_txt}\n\n[지금 장면들 — 번호] 나레이션]\n{lst}\n\n"
              f"이 장이 너무 짧습니다. 줄거리·결말·반전은 절대 바꾸지 말고, 원래 장면은 글자 하나 바꾸지 말고 그대로 두고, "
              f"그 사이사이에 새 장면을 {add}개 끼워 넣어 주세요. 새 장면은 앞뒤가 자연스럽게 이어지게 — 인물끼리 주고받는 대사(“둥근 따옴표”), "
              f"작은 사건, 회상(회상 장면 그림도 밝은 낮 햇살·선명한 색 — 세피아·흑백·어둡고 칙칙한 화면 금지, 옛날 느낌은 옷·소품·건물로만), 복선, 표정·감정 묘사로 긴장감을 더하고, 장면마다 나레이션 200~260자.\n\n"
              '아래 JSON 하나만. 원래 장면은 {"keep": 번호}, 새 장면은 내용을 씁니다(순서대로):\n'
              '{"cuts": [{"keep": 4}, {"narration": "...", "visual": "영어: 나레이션 앞부분에 맞는 가까운 드라마 화면(인물은 이름 대신 역할+외모)", '
              '"shots": ["영어: 가운데 부분 화면", "영어: 끝부분 화면"]}, {"keep": 5}]}')
        for _ in range(2):
            try:
                out = _json_from(_claude(cfg, pr, max_tokens=min(32000, add * 600 + 3000))).get("cuts", [])
                kept = [int(x["keep"]) for x in out if "keep" in x]
                if kept == [int(c["no"]) for c in g["cuts"]]:
                    return out
            except Exception:
                pass
        return [{"keep": int(c["no"])} for c in g["cuts"]]   # 실패하면 그대로

    log(f"장 {len(groups)}개를 동시에 늘리는 중… (지금 약 {long_minutes(data):.0f}분 → 목표 {minutes}분)")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(grow, range(len(groups))))
    from .soften import soften
    by_no = {int(c["no"]): c for c in cuts}
    new_cuts, mapping, n = [], [], 0
    for c in head:
        n += 1
        mapping.append((int(c["no"]), n))
        new_cuts.append(dict(c, no=n))
    for g, res in zip(groups, results):
        first = True
        for x in res:
            n += 1
            if "keep" in x:
                old = by_no[int(x["keep"])]
                mapping.append((int(old["no"]), n))
                c = dict(old, no=n)
            else:
                c = {"no": n, "kind": "image", "chapter": "", "line": "", "speaker": "", "speaker_en": "",
                     "narration": x.get("narration", ""), "visual": soften(x.get("visual", "")),
                     "shots": [soften(s) for s in (x.get("shots") or [])][:2], "new": True}
            c["chapter"] = g["title"] if first else ""
            first = False
            new_cuts.append(c)
    data["cuts"] = new_cuts
    add_cta(data)
    return mapping


def full_line(c):
    """대사 전체 (주고받기면 두 사람 대사를 이어서)"""
    return ((c.get("line") or "").strip() + (" " + c["line2"].strip() if (c.get("line2") or "").strip() else "")).strip()


def sub_text(c):
    """자막용: 주고받기면 두 줄"""
    return (c.get("line") or "").strip() + ("\n" + c["line2"].strip() if (c.get("line2") or "").strip() else "")


def dialog_ko(c):
    """플로우 문구용 대사 줄"""
    t = f"{c.get('speaker', '')} 말함: \"{c.get('line', '')}\""
    if (c.get("line2") or "").strip():
        t += f" → 이어서 {c.get('speaker2', '') or '상대'} 대답: \"{c['line2']}\""
    if is_ja(t):
        t += " (대사는 모두 자연스러운 일본어 발음으로, 따옴표 안 일본어 그대로 말함)"
    return t


def flow_video_ja(c, characters="", solo=False, seconds=8, ratio="vertical 9:16"):
    """일본어 대사 컷의 플로우 문구 — 한국어 문구면 플로우가 한국어로 바꿔 말해서, 영어로 쓰고 맨 앞에 '일본어로만' 못 박음"""
    sp = c.get("speaker_en") or c.get("speaker", "") or "the speaker"
    t = ("LANGUAGE: JAPANESE ONLY. Every spoken word in this clip is natural, fluent Japanese (standard Tokyo accent). "
         "Do NOT speak Korean. Do NOT translate the lines.\n"
         f"{seconds}-second {ratio} video continuing from the attached start image. {c.get('visual', '')}\n"
         f"SPOKEN JAPANESE LINE — say it exactly as written, word for word, once: {sp} says 「{c.get('line', '')}」")
    if (c.get("line2") or "").strip():
        sp2 = c.get("speaker2_en") or c.get("speaker2", "") or "the other person"
        t += (f"\nThen {sp2} replies in Japanese, word for word: 「{c['line2']}」. Only these two speak, taking turns, never at the same time. "
              "Over-the-shoulder two-shot, both faces close and sharp.")
    else:
        t += "\nNo one else speaks. Extreme close-up of the speaker's face (the face fills most of the frame, pupils sharp)."
    if characters:
        t += f"\nKeep every person exactly as in the start image and reference (same face, hair, hair ornament, clothes and colors): {characters}"
    t += ("\n" + acting(c, en=True, solo=solo) + " Detailed facial expressions (eyebrows, eyes, mouth corners), big expressive hand gestures. "
          "Bright, cheerful daylight. ABSOLUTELY NO TEXT: no subtitles, no captions, no letters on screen.")
    return t


def translate_script_ja(cfg, data, only_korean=False):
    """이미 만든 한국어 대본을 일본어로 — 대사·나레이션·제목·설명·태그·썸네일만 바꾸고, 장면(그림·영상 묘사)은 그대로 둠.
    한국어 원문은 line_ko·line2_ko·narration_ko에 남김.
    only_korean=True: 일본어 대본인데 한국어로 남은 칸(컷·제목 등)만 골라서 옮김 — 이미 일본어인 칸은 그대로"""
    if only_korean:
        cuts = [{"no": c["no"], **{k: (c.get(k, "") if is_ko(c.get(k)) else "") for k in ("line", "line2", "narration")}}
                for c in data.get("cuts", []) if any(is_ko(c.get(k)) for k in ("line", "line2", "narration"))]
        src = {"cuts": cuts}
        if is_ko(data.get("title_options")) or is_ko(data.get("title")):
            src["title_options"] = data.get("title_options") or [data.get("title", "")]
        for k in ("description", "pinned_comment", "thumbnail"):
            if (has_ko_line if k != "thumbnail" else is_ko)(data.get(k)):
                src[k] = data.get(k)
        if is_ko(data.get("tags")):
            src["tags"] = data.get("tags")
        if not cuts and len(src) == 1:
            data["lang"] = "ja"
            return data
    else:
        cuts = [{"no": c["no"], "line": c.get("line", ""), "line2": c.get("line2", ""), "narration": c.get("narration", "")}
                for c in data.get("cuts", [])]
        src = {"title_options": data.get("title_options") or [data.get("title", "")], "description": data.get("description", ""),
               "pinned_comment": data.get("pinned_comment", ""), "thumbnail": data.get("thumbnail", []), "cuts": cuts}
    prompt = ("아래 한국어 영상 대본을 일본 시청자용으로 옮겨 주세요. 뜻·흐름·순서는 그대로, 말투는 일본 사람이 실제로 쓰는 자연스럽고 친근한 です・ます체 "
              "(번역투 금지, 짧은 문장). 8초 대사(line+line2)는 일본어 26~40자. 나레이션은 같은 길이로. "
              "띠는 일본식(うさぎ年, いのしし年 …), 사주는 '韓国式サジュ（四柱推命）', 오늘이 선녀는 'オヌリ仙女'. "
              "'사주자판기에서 확인해 보세요' 같은 마지막 안내는 '…はプロフィールのリンクから' 식으로 프로필 링크 안내로 바꾸고 사이트 이름은 말하지 않음. "
              "돈·병원 같은 격한 말은 財運 등 부드러운 말로. '사진 한 장으로 관상을 본다' 같은 말은 빼고 'もっと詳しく知りたい方は、プロフィールのリンクからどうぞ。'로. 빈 칸은 빈 칸 그대로. "
              "tags는 일본어 해시태그 단어 15개 안팎(쉼표 구분), thumbnail은 일본어 짧은 문구로.\n"
              + json.dumps(src, ensure_ascii=False) +
              '\nJSON 하나만: {"title_options": [...], "description": "...", "pinned_comment": "...", "tags": "...", "thumbnail": [...], '
              '"cuts": [{"no": 1, "line": "日本語", "line2": "", "narration": ""}, ...]}')
    out = _json_from(_claude(cfg, prompt, max_tokens=min(64000, 3000 + len(json.dumps(src, ensure_ascii=False)) * 4)))
    by_no = {str(c.get("no")): c for c in out.get("cuts", [])}
    for c in data.get("cuts", []):
        o = by_no.get(str(c["no"]))
        if not o:
            continue
        for k in ("line", "line2", "narration"):
            if only_korean and not is_ko(c.get(k)):
                continue
            if (c.get(k) or "").strip() and (o.get(k) or "").strip():
                if not is_ko(c.get(k + "_ko")) or not only_korean:
                    c[k + "_ko"] = c[k]
                c[k] = o[k].strip()
    for k in ("title_options", "description", "pinned_comment", "tags", "thumbnail"):
        if out.get(k) and (not only_korean or k in src):
            data[k] = out[k]
    if data.get("title_options"):
        data["title"] = data["title_options"][0]
    if (data.get("voices") or "").strip() and "Japanese" not in data["voices"]:
        data["voices"] = data["voices"].replace("Korean woman", "woman").replace("Korean man", "man") + "; everyone speaks natural, fluent Japanese"
    data["lang"] = "ja"
    return data


SHORT_LINE = 20   # 8초 영상에 이보다 짧으면 빈 시간이 남음 (10초 컷은 아래 short_line_for)


def short_line_for():
    return 30 if CLIP_SEC >= 10 else SHORT_LINE


def fill_locks(cfg, data):
    """예전 대본에 없던 고정 설명(인물 목소리·배경·열쇠 물건)을 대본을 보고 채움 — 장면·목소리가 컷마다 바뀌는 것 방지"""
    brief = {"characters": data.get("characters", ""),
             "cuts": [{"no": c.get("no"), "speaker": c.get("speaker", ""), "line": c.get("line", ""), "narration": c.get("narration", "")[:80], "visual": c.get("visual", "")[:200]} for c in data.get("cuts", [])]}
    prompt = ("아래 쇼츠 대본의 모든 영상·그림이 한 편의 드라마처럼 자연스럽게 이어지도록, 컷마다 똑같이 붙일 고정 설명 세 가지를 영어로 써 주세요.\n"
              "- voices: 말하는 인물마다 목소리(나이, 높낮이, 빠르기, 말투)를 한 줄씩. 사람끼리 확실히 구별되게.\n"
              "- setting: 이야기 전체 장소를 1~2곳으로 정해 아주 구체적으로(방 구조, 가구, 창, 빛). 장면마다 다른 집처럼 보이면 안 됨.\n"
              "- props: 이야기의 열쇠 물건이 있으면 모양·색·크기·흠집까지 아주 구체적으로(없으면 빈칸).\n"
              "- cast: (한국어) 인물 고정표 — 사람마다 한 줄, ' / '로 구분: 역할=나이·머리(길이·가르마·묶음·색)·얼굴 표시 한 가지(안경·점 등)·옷(종류+정확한 한 가지 색). characters 설명과 똑같은 모습으로.\n"
              + json.dumps(brief, ensure_ascii=False) + '\nJSON 하나만: {"voices": "...", "setting": "...", "props": "...", "cast": "..."}')
    out = _json_from(_claude(cfg, prompt, max_tokens=2000))
    for k in ("voices", "setting", "props", "cast"):
        if isinstance(out.get(k), str):
            data[k] = out[k].strip()
    return data


def fix_short_lines(cfg, data):
    """짧은 대사를 뜻은 그대로 두고 22~32자로 늘림 (8초 영상에 빈 시간이 안 남게)"""
    short = [c for c in data.get("cuts", []) if c.get("kind") == "video" and 0 < len(full_line(c)) < short_line_for()]
    sec_ = video_seconds_for()
    ko_rng, ja_rng = ("55~65", "42~52") if sec_ >= 10 else ("22~32", "26~36")
    if not short:
        return data
    items = {str(c["no"]): {"line": c.get("line", ""), "line2": c.get("line2", ""), "speaker": c.get("speaker", ""), "speaker2": c.get("speaker2", "")} for c in short}
    prompt = (f"아래 영상 대사들이 {sec_}초 영상에 비해 너무 짧아서 빈 시간이 남습니다. 뜻·말투·감정은 그대로 두고, "
              f"line과 line2(있으면)를 합쳐 띄어쓰기 포함 {ko_rng}자가 되게 자연스럽게 늘려 주세요. 한 사람 대사면 한마디 덧붙이고, "
              "상대가 받아치는 말(line2)을 새로 넣어 주고받게 만들어도 됩니다(그때 speaker2도). "
              "돈·병원·내놔 같은 격한 말은 쓰지 마세요.\n"
              + (f"[일본어 대사] 대사는 일본어 그대로 자연스러운 일본어로 늘리고, 길이는 일본어 {ja_rng}자로.\n" if lang_of(data) == "ja" else "")
              + json.dumps(items, ensure_ascii=False) +
              '\nJSON 하나만: {"컷번호": {"line": "...", "line2": "", "speaker2": ""}, ...}')
    try:
        out = _json_from(_claude(cfg, prompt, max_tokens=2000))
        for c in short:
            o = out.get(str(c["no"])) or {}
            if isinstance(o, str):
                o = {"line": o}
            new = {"line": str(o.get("line", "")).strip().strip('"'), "line2": str(o.get("line2", "")).strip().strip('"')}
            if new["line"] and SHORT_LINE <= len((new["line"] + " " + new["line2"]).strip()) <= 36:
                c["line"], c["line2"] = new["line"], new["line2"]
                if new["line2"] and o.get("speaker2"):
                    c["speaker2"] = str(o["speaker2"])
    except Exception:
        pass
    return data


def clean_upload(data):
    """유튜브가 '동영상을 저장하지 못했습니다'로 거부하는 것 미리 정리:
    태그 합계 500자 넘음, 태그·제목·설명 속 < > 기호, 제목 100자 넘음, 설명 5000자 넘음"""
    if not isinstance(data, dict):
        return data
    seen, keep, total = set(), [], 0
    for t in str(data.get("tags", "")).replace("#", "").replace("<", "").replace(">", "").split(","):
        t = t.strip()
        if not t or t.lower() in seen or len(t) > 30:
            continue
        if data.get("lang") == "ja" and _HANGUL.search(t):   # 일본어 영상에는 한글 태그를 넣지 않음
            continue
        add = len(t) + (2 if " " in t else 0) + (1 if keep else 0)   # 띄어쓰기 있는 태그는 유튜브가 따옴표를 붙여 셈
        if total + add > 450:
            break
        seen.add(t.lower()); keep.append(t); total += add
    data["tags"] = ",".join(keep)
    for k in ("title", "description", "pinned_comment"):
        if isinstance(data.get(k), str):
            data[k] = data[k].replace("<", "〈").replace(">", "〉")
    if isinstance(data.get("title_options"), list):
        data["title_options"] = [str(x).replace("<", "〈").replace(">", "〉")[:100] for x in data["title_options"]]
    if isinstance(data.get("title"), str):
        data["title"] = data["title"][:100]
    if isinstance(data.get("description"), str):
        data["description"] = data["description"][:4900]
    return data


CLIP_SEC = 8   # 대사 영상 한 컷 길이 — 기본 8초, 채널·프로젝트가 정하면 그 값(오늘이 쇼츠 10초)


def video_seconds_for(line=None):
    """대사 영상 한 컷 길이 (기본 8초 — 플로우에서 4초·6초는 만들어지지 않음. 오늘이 쇼츠는 10초)"""
    return CLIP_SEC


# ---------------- 2-0. 대표님이 쓴 대본 그대로 → 컷 나누기 ----------------
def _split_story(text, size=2600):
    """긴 대본을 장(### / N장 / [장 …]) 경계에서 나눔. 장 표시가 없으면 빈 줄 기준으로 약 size자씩."""
    lines = text.splitlines()
    heads = [i for i, l in enumerate(lines) if re.match(r"\s*(#{1,4}\s|\[?\s*(\d+|[일이삼사오육칠팔구십]+)\s*장[\s.\]]|\[\s*오프닝)", l)]
    parts = []
    if len(heads) >= 2:
        bounds = ([0] if heads[0] > 0 else []) + heads + [len(lines)]
        for a, b in zip(bounds, bounds[1:]):
            t = "\n".join(lines[a:b]).strip()
            if t:
                parts.append(t)
    else:
        cur = ""
        for para in re.split(r"\n\s*\n", text):
            if cur and len(cur) + len(para) > size:
                parts.append(cur.strip()); cur = ""
            cur += para + "\n\n"
        if cur.strip():
            parts.append(cur.strip())
    # 너무 짧은 조각(오프닝 등)은 다음 조각과 합침
    out = []
    for t in parts:
        if out and len(out[-1]) < 700:
            out[-1] = out[-1] + "\n\n" + t
        else:
            out.append(t)
    return out


def script_from_text(cfg, channel, title, text):
    data = _script_from_text(cfg, channel, title, text)
    if isinstance(data, dict) and channel.get("lang") == "ja":
        data["lang"] = "ja"
        data = ensure_ja(cfg, data)
    return data


def _script_from_text(cfg, channel, title, text):
    """대표님 대본을 글 그대로 컷으로 나눔. 긴 대본(롱폼)은 장별로 나눠 동시에 처리 — 한 번에 하면 오래 걸리고 끊김."""
    parts = _split_story(text) if len(text) > 3500 else [text]
    if len(parts) <= 1:
        return _script_from_text_one(cfg, channel, title, text)
    from concurrent.futures import ThreadPoolExecutor
    # 1) 첫 조각에서 제목·설명·인물·배경·고정표를 정함 (전체 줄거리를 짧게 함께 보여 줌)
    outline = "\n".join(f"- {i + 1}부분 첫머리: {p_[:120]}" for i, p_ in enumerate(parts))
    first = _script_from_text_one(cfg, channel, title, parts[0], context=f"[전체 대본의 흐름 — 제목·설명·인물·배경은 전체를 보고 정할 것]\n{outline}\n[전체 끝부분]\n{text[-600:]}")
    fixed = {k: first.get(k, "") for k in ("characters", "cast", "voices", "setting", "props")}
    # 2) 나머지 조각은 같은 인물·배경으로 동시에
    def run(t):
        return _script_from_text_one(cfg, channel, title, t, fixed=fixed)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rest = list(pool.map(run, parts[1:]))
    cuts = list(first.get("cuts", []))
    for r in rest:
        cuts += r.get("cuts", [])
    for i, c in enumerate(cuts, 1):
        c["no"] = i
    first["cuts"] = cuts
    return first


def _script_from_text_one(cfg, channel, title, text, context="", fixed=None):
    fmt = channel.get("format", "shorts")
    prompt = f"""아래는 대표님이 직접 쓴 유튜브 영상 대본입니다. 글(대사·나레이션)은 한 글자도 바꾸지 말고 그대로 쓰면서,
영상 자판기용 컷으로 나눠 주세요. 대사가 길면 컷을 여러 개로 나눠도 되지만 내용은 그대로 둡니다.
{("[일본어 영상 — 위 문장보다 우선] 대본이 한국어면 내용·흐름·순서는 한 줄도 빼거나 보태지 말고, 대사·나레이션만 자연스러운 일본어로 옮겨 line·line2·narration에 쓰세요. 원래 한국어 글은 line_ko·line2_ko·narration_ko에 그대로 두세요. 대본이 이미 일본어면 그대로 쓰고 _ko 칸에 한국어 뜻을 적으세요. 제목·설명·태그·썸네일 문구도 일본어로." + chr(10)) if channel.get("lang") == "ja" else ""}
[채널] {channel['name']}  (형식: {'가로 롱폼' if fmt == 'longform' else '세로 쇼츠'})
[화면 규칙]
{chr(10).join('- ' + r for r in channel['rules'] if '컷' in r or '화면' in r or 'visual' in r or '클로즈업' in r)}
- 대사 컷(kind "video") = 말하는 사람 얼굴 아주 가까운 클로즈업(눈동자까지). line은 대본 그대로 — 영상 길이는 글자 수에 맞춰 4·6·8·10초(50자 넘으면 컷을 나눔).
- 나레이션 컷(kind "image") = 나레이션 내용에 맞는 화면. 나레이션이 12초보다 길면 컷을 나눈다. visual(앞부분)+shots 2개(가운데·끝부분).
- 대사·장면 묘사에는 돈·병원·내놔 같은 격한 말 대신 부드러운 말 (나레이션 글은 그대로).
{IMAGE_RULES_KO}

[제목] {title or '(없음 — 대본에 맞게 3개 만들어 주세요)'}
{context}
{("[이미 정해진 인물·배경 — characters·cast·voices·setting·props 칸에 아래를 한 글자도 바꾸지 말고 그대로 넣고, visual도 이 모습 그대로]" + chr(10) + json.dumps(fixed, ensure_ascii=False)) if fixed else ""}
[대본]
{text}

아래 JSON 하나만 출력하세요.
{{"title_options": ["제목이 있으면 그 제목을 첫 번째로, 나머지 2개는 비슷한 후보"],
 "description": "유튜브 설명 3~5줄 (줄바꿈은 \\n)", "tags": "쉼표 구분 태그 15개 안팎", "pinned_comment": "고정 댓글 한 줄",
 "thumbnail": ["윗줄 10자 이내", "핵심 8자 이내", ""], "music_mood": "배경음악 분위기",
 "cast": "인물 고정표(한국어, 사람마다 한 줄, ' / '로 구분): 역할=나이·머리(길이·가르마·묶음·색)·얼굴 표시 한 가지(안경·점·보조개 등)·옷(종류+정확한 한 가지 색, 무늬 없음) — 예) 며느리=30대·어깨 아래 긴 생머리 낮게 하나로 묶음·오른쪽 눈 밑 작은 점·노란 니트 / 시어머니=60대·짧은 회색 파마·금테 안경·진분홍 카디건. 모든 그림·영상에서 이 모습 그대로",
 "characters": "등장인물 외모 설명(cast와 똑같은 내용을 영어로, 사람마다 머리 모양·얼굴 표시·옷 종류와 정확한 색까지)(영어, 실제 나이보다 젊어 보이게, 깔끔하게 — 옷은 인물마다 서로 겹치지 않는 또렷하고 선명한 한 가지 대표 색(예: 엄마 진분홍 카디건, 아들 쨍한 파란 셔츠, 며느리 노란 니트, 사장님 초록 앞치마; 회색·베이지·검정 같은 흐린 색 금지)을 정해 끝까지 같은 옷)",
 "voices": "인물별 고정 목소리(영어, 대사 영상마다 똑같이 붙여서 같은 목소리가 나게): 사람마다 나이·높낮이·빠르기·말투 — 예) the mother-in-law: calm, low-pitched, slightly husky voice of a woman in her late 60s, slow and warm; the daughter-in-law: soft mid-pitched voice of a woman in her 30s, gentle and polite",
 "setting": "고정 배경(영어, 이야기 전체 장소는 1~2곳만 — 장면마다 다른 방·다른 집으로 바뀌지 않게): 예) the same bright modern hanok-style living room with paper lattice sliding doors, a long low wooden table, warm daylight",
 "props": "이야기의 열쇠 물건(영어, 장면마다 모양·색·크기가 똑같이 보이게 아주 구체적으로; 없으면 빈칸): 예) an old palm-sized off-white ceramic rice bowl with one dark crack line on the rim and faint brown stains",
 "cuts": [
  {{"no": 1, "kind": "video", "line": "대본의 대사 그대로", "speaker": "누가 누구에게", "speaker_en": "English: the speaker + look", "acting": "대본 흐름에 맞는 감정·말투·몸동작 한 줄(대사 글자는 바꾸지 말고 연기 방법만)", "acting_en": "same in English", "narration": "", "visual": "영어 장면"}},
  {{"no": 2, "kind": "image", "line": "", "speaker": "", "narration": "대본의 나레이션 그대로", "visual": "영어 장면", "shots": ["영어", "영어"]}}
 ]}}"""
    data = _json_from(_claude(cfg, prompt, max_tokens=min(64000, 4000 + len(text) * 6)))
    # 나레이션이 있는 대본인데 그림 컷이 하나도 없거나 컷이 너무 적으면(답이 잘림) 한 번 더
    if len(text) > 600 and (not any(c.get("kind") == "image" for c in data.get("cuts", [])) or len(data.get("cuts", [])) < 4):
        data2 = _json_from(_claude(cfg, prompt + "\n\n(중요: 대본 끝까지 빠짐없이 — 나레이션은 kind \"image\" 컷으로 — 모든 컷을 완성해서, 설명 없이 JSON 하나만 출력하세요.)", max_tokens=64000))
        if len(data2.get("cuts", [])) > len(data.get("cuts", [])):
            data = data2
    for i, c in enumerate(data.get("cuts", []), 1):
        c["no"] = i
        c.setdefault("line", ""); c.setdefault("narration", ""); c.setdefault("speaker", "")
    up = channel.get("upload", {})
    if up.get("description_tail") and up["description_tail"] not in data.get("description", ""):
        data["description"] = data.get("description", "").rstrip() + "\n" + up["description_tail"]
    if up.get("base_tags"):
        have = [t.strip() for t in data.get("tags", "").split(",") if t.strip()]
        data["tags"] = ",".join(have + [t for t in up["base_tags"].split(",") if t not in have])
    data["format"] = fmt
    from .soften import soften
    for c in data.get("cuts", []):
        c["visual"] = soften(c.get("visual", ""))   # 대사는 대표님 글 그대로 (플로우 문구에서만 순화됨)
        c["shots"] = [soften(x) for x in (c.get("shots") or [])][:2]
    return data


def add_shots(cfg, data):
    """이미 만든 대본의 그림 컷마다 '추가 화면 2개'(나레이션 가운데·끝부분에 맞는 장면)를 써 줌"""
    items = [{"no": c["no"], "narration": c.get("narration", ""), "visual": c.get("visual", "")}
             for c in data.get("cuts", []) if c.get("kind") == "image"]
    prompt = f"""아래 영상 대본의 그림 컷마다, 나레이션을 3등분했을 때 가운데·끝부분 내용에 딱 맞는 화면 묘사 2개를 영어로 써 주세요.
첫 화면(visual)은 이미 있으니 그 다음 두 화면만. 엉뚱한 장면 금지 — 나레이션이 말하는 그 사람의 반응 얼굴, 또는 그 순간의 음식·물건·자리.
얼굴은 아주 가깝게(눈동자까지), 멀리서 찍은 장면 금지, 한 장에 한 장면.
{IMAGE_RULES_KO}
등장인물: {data.get('characters','')}
컷 목록: {json.dumps(items, ensure_ascii=False)}
JSON 하나만 출력: {{"컷번호": ["가운데 화면", "끝 화면"], ...}}"""
    out = _json_from(_claude(cfg, prompt, max_tokens=4000))
    return {str(k): v for k, v in out.items() if isinstance(v, list)}


def fix_visuals(cfg, data):
    """나레이션과 안 맞는 그림 문구(visual·shots)를 찾아 그 컷만 다시 씀. 반환: 고친 컷 번호 목록"""
    items = []
    for c in data.get("cuts", []):
        if c.get("kind") != "image":
            continue
        items.append({"no": c["no"], "narration": c.get("narration_ko") or c.get("narration", ""),
                      "visual": c.get("visual", ""), "shots": list(c.get("shots") or [])})
    if not items:
        return []
    prompt = f"""아래 영상 대본의 그림 컷마다, 그림 문구(visual = 첫 화면, shots = 가운데·끝 화면)가 그 컷의 나레이션 내용과 맞는지 하나하나 확인하세요.
다른 컷 이야기를 그리고 있거나(예: 나레이션은 오행 이야기인데 그림은 설날 떡국 상), 나레이션과 상관없는 장면이면 '안 맞음'입니다.
안 맞는 컷만 골라, 그 나레이션의 앞·가운데·끝부분에 딱 맞는 화면 3개를 영어로 새로 써 주세요. 맞는 컷은 절대 넣지 마세요.
얼굴은 아주 가깝게(눈동자까지) 또는 이야기 속 물건 아주 가까이, 멀리서 찍은 장면 금지, 한 장에 한 장면, 글자 없이.
{IMAGE_RULES_KO}
등장인물: {data.get('characters','')}
컷 목록: {json.dumps(items, ensure_ascii=False)}
JSON 하나만 출력 (안 맞는 컷이 없으면 {{}}): {{"컷번호": {{"visual": "첫 화면", "shots": ["가운데 화면", "끝 화면"]}}, ...}}"""
    out = _json_from(_claude(cfg, prompt, max_tokens=8000))
    from .soften import soften
    by_no = {str(c["no"]): c for c in data.get("cuts", []) if c.get("kind") == "image"}
    fixed = []
    for k, v in (out or {}).items():
        c = by_no.get(str(k))
        if not c or not isinstance(v, dict) or not (v.get("visual") or "").strip():
            continue
        c["visual"] = soften(v["visual"])
        if isinstance(v.get("shots"), list) and v["shots"]:
            c["shots"] = [soften(x) for x in v["shots"]][:2]
        fixed.append(int(c["no"]))
    return sorted(fixed)


def pick_key_scenes(cfg, data):
    """썸네일에 쓸 핵심 장면 2곳(컷 번호)을 고름 — 가장 감정이 큰 순간·반전 순간"""
    items = [{"no": c["no"], "text": (c.get("line") or c.get("narration", ""))[:120], "visual": c.get("visual", "")[:150]}
             for c in data.get("cuts", [])]
    prompt = ("유튜브 썸네일로 쓸 '핵심 장면' 2곳을 고르세요: ① 가장 큰 갈등·충격 순간 ② 반전이나 눈물 나는 순간. "
              "얼굴 표정이 크게 보이는 장면을 우선. 컷 목록: " + json.dumps(items, ensure_ascii=False) +
              '\nJSON 하나만: {"scenes": [컷번호, 컷번호]}')
    out = _json_from(_claude(cfg, prompt, max_tokens=300))
    return [int(x) for x in out.get("scenes", [])][:2]


def match_images(cfg, slots, images):
    """올린 그림들을 보고 어느 자리(컷)에 맞는지 AI가 짝지어 줌.
    slots: {"2": "장면 설명", "2-2": "...", ...}, images: [bytes, ...] → ["2-2", "4", ...] (같은 길이)"""
    import anthropic, io
    from PIL import Image
    c = anthropic.Anthropic(api_key=cfg["anthropic_api_key"])
    content = [{"type": "text", "text":
                "아래 '자리 목록'의 장면 설명과, 뒤에 오는 그림들을 비교해서 각 그림이 어느 자리에 가장 맞는지 짝지어 주세요. "
                "먼저 그림마다 누가(인물·옷·나이), 무엇을(행동·표정), 무엇이 크게 보이는지(얼굴/음식/물건) 속으로 확인한 뒤, 그 특징이 가장 잘 맞는 설명을 고르세요. "
                "한 자리에 그림 하나씩, 맞는 자리가 없으면 \"없음\". 인물 여러 명이 나란히 선 기준 그림은 \"없음\".\n"
                "자리 목록:\n" + "\n".join(f"- {k}: {v}" for k, v in slots.items())}]
    for i, b in enumerate(images, 1):
        im = Image.open(io.BytesIO(b)).convert("RGB"); im.thumbnail((512, 512))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=75)
        content.append({"type": "text", "text": f"그림 {i}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.b64encode(buf.getvalue()).decode()}})
    content.append({"type": "text", "text": '설명 없이 JSON 하나만 출력: {"1": "자리", "2": "자리", ...} (그림 번호 → 자리 이름, 자리 목록에 있는 이름 그대로)'})
    out = {}
    for _try in range(2):
        r = c.messages.create(model=cfg["claude_model"], max_tokens=2000, **({} if cfg.get("claude_thinking") else {"thinking": {"type": "disabled"}}),
                              system="You match images to slots. Reply with ONLY a JSON object, no other text.",
                              messages=[{"role": "user", "content": content}])
        txt = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        try:
            out = _json_from(txt)
            break
        except Exception:
            # JSON이 아니어도 '1: 2-2' 같은 줄은 읽어 보기
            for m in re.finditer(r"(\d+)\s*[:：→-]+\s*\"?([0-9]+(?:-[0-9]+)?)\"?", txt):
                out[m.group(1)] = m.group(2)
            if out:
                break
    res, used = [], set()
    for i in range(1, len(images) + 1):
        v = str(out.get(str(i), "없음"))
        if v in slots and v not in used:
            res.append(v); used.add(v)
        else:
            res.append("넣지 않음")
    return res


# ---------------- 2-1. 한 단어 → 주제 후보 ----------------
TOPIC_FRAMES = [
    ("감동", "숨은 희생", "모르고 지나쳤던 누군가의 희생이 밝혀져 눈물로 끝남"),
    ("사이다", "편들어 주기", "당하던 사람 편을 가족·제3자가 들어 주며 통쾌하게 끝남"),
    ("진상", "역관광", "무례한 사람이 자기가 무시한 사람의 정체를 알고 얼어붙음"),
    ("갈등→화해", "서로의 사정", "다투던 두 사람이 서로의 사정을 알고 손잡음"),
    ("반성", "깨달음", "당연하게 여기던 사람이 직접 해 보고 고마움을 깨달음(웃음+찡함)"),
    ("오해", "엇갈림", "작은 오해가 커졌다가 뜻밖의 진실로 풀림"),
    ("복", "작은 친절의 보답", "오래전 베푼 작은 친절이 몇 년 뒤 큰 보답으로 돌아옴"),
    ("세대", "옛날 방식 vs 요즘 방식", "세대 차이로 부딪치다 서로의 방식에서 배움"),
]


def suggest_topics(cfg, channel, keyword, avoid=None):
    """서로 다른 이야기 틀(감동·사이다·진상·화해·반성·오해·보답·세대)을 하나씩 정해 주어 비슷비슷하지 않게"""
    import random
    pool = [tuple(x) for x in channel.get("topic_frames") or []] or TOPIC_FRAMES   # 채널 전용 주제 틀이 있으면 그것으로
    frames = random.sample(pool, min(6, len(pool)))
    frame_txt = "\n".join(f"{k + 1}번: [{a}] {b} — 결말: {c}" for k, (a, b, c) in enumerate(frames))
    avoid_txt = ("\n[이미 만든 이야기 — 이것과 겹치는 소재·관계·반전 금지]\n" + "\n".join("- " + t for t in (avoid or [])[:40])) if avoid else ""
    prompt = f"""당신은 조회수가 잘 나오는 한국 유튜브 스토리 작가입니다.
[채널] {channel['name']}
[채널 규칙]
{chr(10).join('- ' + r for r in channel['rules'])}
{avoid_txt}

키워드: "{keyword or '자유'}"
이 키워드로 이야기 주제 6개를 만드세요. 6개는 아래 '이야기 틀'을 하나씩 따라서, 서로 완전히 다르게:
{frame_txt}

{channel.get("topic_note") or ""}
[겹치지 않게 — 꼭 지킬 것]
- 주인공 관계를 6개 모두 다르게(예: 시어머니-며느리, 아버지-아들, 손님-사장, 이웃, 옛 친구, 부부, 손주-할머니, 직원-사장…).
- 장소도 다르게(집 식탁, 동네 식당, 시장, 명절 시댁, 병문안이 아닌 일상 장소 등).
- 반전의 종류도 다르게: '알고 보니 부자/회장', '알고 보니 아팠다' 같은 흔한 반전은 6개 중 최대 1개.
- 결말 문장도 다르게: 눈물, 통쾌함, 웃음, 화해, 반성, 뜻밖의 선물 — 같은 감정으로 끝나는 주제가 2개 이상이면 안 됨.
- 제목 끝맺음도 다르게: "…했다", "…의 정체", "…한마디에", 질문형, 대사 인용형을 섞을 것.

아래 JSON 하나만 출력하세요.
{{"ideas": [{{"frame": "틀 이름(예: 사이다)", "title": "주제 제목(20자 안팎, 궁금증 생기게)", "twist": "핵심 반전 한 줄(30자 안팎)", "ending": "끝나는 장면 한 줄(20자 안팎)"}}]}}"""
    try:
        data = _json_from(_claude(cfg, prompt, max_tokens=6000))
    except Exception:
        data = _json_from(_claude(cfg, prompt + "\n\n(중요: 설명 없이 JSON 하나만 출력하세요.)", max_tokens=8000))
    return data.get("ideas", [])[:6]


# ---------------- 3. 이미지 (나노바나나) ----------------
def make_image(cfg, prompt, out_path, aspect="9:16", ref=None):
    """ref: 등장인물 기준 그림 — 넣으면 모든 컷에서 같은 사람으로 그림"""
    from google.genai import types
    client = _gclient(cfg)
    contents = prompt
    if ref and Path(ref).exists():
        mime = "image/png" if str(ref).lower().endswith(".png") else "image/jpeg"
        contents = [types.Part.from_bytes(data=Path(ref).read_bytes(), mime_type=mime),
                    "The attached image is the CHARACTER REFERENCE. Keep exactly the same people "
                    "(same faces, hair, age, clothes) in this new scene. Do not copy its layout. " + prompt]
    def call(m):
        # 고화질(2K)로 먼저 요청 → 모델이 못 하면 기본 크기로
        for size in (cfg.get("image_size", "2K"), None):
            ic = types.ImageConfig(aspect_ratio=aspect, image_size=size) if size else types.ImageConfig(aspect_ratio=aspect)
            try:
                return client.models.generate_content(
                    model=m, contents=contents,
                    config=types.GenerateContentConfig(response_modalities=["IMAGE"], image_config=ic))
            except Exception as e:
                if size and any(k in str(e) for k in ("400", "INVALID_ARGUMENT", "image_size")):
                    continue
                raise

    r = _with_retry(call,
        [cfg["gemini_image_model"], "gemini-nano-banana-2.1", "gemini-3.1-flash-image", "gemini-3.1-flash-image-preview"])
    for cand in r.candidates or []:
        for part in cand.content.parts or []:
            if getattr(part, "inline_data", None) and part.inline_data.data:
                data = part.inline_data.data
                if isinstance(data, str):
                    data = base64.b64decode(data)
                Path(out_path).write_bytes(data)
                return out_path
    raise RuntimeError("이미지가 만들어지지 않았어요 (안전 필터에 걸렸을 수 있어요). 장면 묘사를 바꿔 다시 해 보세요.")


# ---------------- 4. 대사 영상 (Veo) ----------------
def make_video(cfg, prompt, out_path, first_frame=None, aspect="9:16", log=print):
    from google.genai import types
    client = _gclient(cfg)
    img = None
    if first_frame and Path(first_frame).exists():
        mime = "image/png" if str(first_frame).lower().endswith(".png") else "image/jpeg"
        img = types.Image(image_bytes=Path(first_frame).read_bytes(), mime_type=mime)
    # 1순위: 구글 새 영상 모델 Gemini Omni Flash (Interactions API) — 플로우와 같은 모델
    errors = []
    try:
        return _omni_video(client, cfg, prompt, first_frame, out_path, aspect, log)
    except Exception as e:
        msg = str(e)
        if "exceeded your current quota" in msg or "billing" in msg.lower():
            raise RuntimeError("대사 영상은 구글 결제(Billing)를 켜야 만들 수 있어요.")
        errors.append(f"omni: {msg[:120]}")
    # 예비: 예전 방식(Veo 등)
    models = []
    for m in [cfg.get("veo_model"), "gemini-omni-1.1-flash", "gemini-omni-flash-preview",
              "veo-3.1-fast-generate-preview", "veo-3.1-lite-generate-preview", "veo-3.1-generate-preview"]:
        if m and m not in models:
            models.append(m)
    for m in models:
        kw = dict(model=m, prompt=prompt,
                  config=types.GenerateVideosConfig(aspect_ratio=aspect,
                                                    duration_seconds=int(cfg.get("video_seconds", 8)),
                                                    number_of_videos=1))
        if img is not None:
            kw["image"] = img
        try:
            op = client.models.generate_videos(**kw)
        except Exception as e:
            msg = str(e)
            if "exceeded your current quota" in msg or "billing" in msg.lower():
                raise RuntimeError("대사 영상은 구글 결제(Billing)를 켜야 만들 수 있어요.")
            op = None
            if int(cfg.get("video_seconds", 8)) > 8 and "duration" in msg.lower():   # 10초를 못 만드는 모델이면 8초로
                try:
                    kw["config"] = types.GenerateVideosConfig(aspect_ratio=aspect, duration_seconds=8, number_of_videos=1)
                    op = client.models.generate_videos(**kw)
                    log("   (이 모델은 10초가 안 돼서 8초로 만들어요)")
                except Exception as e2:
                    msg = str(e2)
            if op is None:
                errors.append(f"{m}: {msg[:80]}")
                continue
        log(f"   ({m} 모델로 만드는 중)")
        waited = 0
        while not op.done:
            time.sleep(8); waited += 8
            log(f"   … 영상 만드는 중 ({waited}초)")
            op = client.operations.get(op)
            if waited > 600:
                raise RuntimeError("영상이 10분 넘게 안 나와서 멈췄어요.")
        vids = getattr(op.response, "generated_videos", None) or []
        if not vids:
            raise RuntimeError("영상이 만들어지지 않았어요 (안전 필터일 수 있어요). 장면 묘사를 바꿔 보세요.")
        v = vids[0]
        client.files.download(file=v.video)
        v.video.save(str(out_path))
        return out_path
    raise RuntimeError("이 구글 키로 쓸 수 있는 영상 모델이 없어요 → 플로우로 만들어 올려 주세요. (" + " / ".join(errors)[:300] + ")")


def _omni_video(client, cfg, prompt, first_frame, out_path, aspect, log):
    model = cfg.get("omni_model") or "gemini-omni-1.1-flash"
    if not hasattr(client, "interactions"):
        raise RuntimeError("구글 프로그램(google-genai)이 옛 버전이에요. 실행하기.bat으로 다시 켜면 새로 받아요.")
    text = prompt + f" About {int(cfg.get('video_seconds', 8))} seconds long, single continuous shot."
    if first_frame and Path(first_frame).exists():
        mime = "image/png" if str(first_frame).lower().endswith(".png") else "image/jpeg"
        b64 = base64.b64encode(Path(first_frame).read_bytes()).decode()
        inp = [{"type": "image", "data": b64, "mime_type": mime},
               {"type": "text", "text": "Use this image as the first frame. " + text}]
    else:
        inp = text
    log(f"   ({model} 모델로 영상 만드는 중 — 1~3분)")
    it = client.interactions.create(model=model, input=inp,
                                    response_format={"type": "video", "aspect_ratio": aspect, "delivery": "uri"})
    vo = it.output_video
    if getattr(vo, "data", None):
        data = vo.data
        Path(out_path).write_bytes(base64.b64decode(data) if isinstance(data, str) else data)
        return out_path
    uri = getattr(vo, "uri", None)
    if not uri:
        raise RuntimeError("영상이 만들어지지 않았어요 (안전 필터일 수 있어요).")
    name = uri.split("/")[-1].split("?")[0]
    waited = 0
    while True:
        st_ = client.files.get(name=f"files/{name}").state.name
        if st_ == "ACTIVE":
            break
        if st_ == "FAILED":
            raise RuntimeError("영상 만들기 실패 (안전 필터일 수 있어요).")
        time.sleep(5); waited += 5
        log(f"   … 영상 마무리 중 ({waited}초)")
        if waited > 600:
            raise RuntimeError("영상이 10분 넘게 안 나와서 멈췄어요.")
    try:
        client.files.download(file=uri, destination=str(out_path))
    except TypeError:
        data = client.files.download(file=uri)
        Path(out_path).write_bytes(data)
    if not Path(out_path).exists() or Path(out_path).stat().st_size == 0:
        data = client.files.download(file=uri)
        Path(out_path).write_bytes(data)
    return out_path


# ---------------- 5. 나레이션 목소리 ----------------
def _tts_interactions(client, cfg, model, text, out_wav):
    """구글 새 목소리 방식(Interactions API, gemini-3.8 TTS) — 말투는 '지시'가 아니라 꼬리표로 붙여서 읽지 않음"""
    content = {"type": "text", "text": text}
    style = (cfg.get("tts_style") or "").strip()
    if style:
        content["annotations"] = [{"type": "speech_metadata", "style": style}]
    it = client.interactions.create(
        model=model,
        input=[{"type": "user_input", "content": [content]}],
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": cfg.get("tts_voice", "Kore")}]},
    )
    data = it.output_audio.data
    data = base64.b64decode(data) if isinstance(data, str) else data
    if data[:4] != b"RIFF":           # 혹시 날것 소리로 오면 wav로 감싸기
        if len(data) % 2:
            data = data[:-1]
        with wave.open(str(out_wav), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(data)
    else:
        Path(out_wav).write_bytes(data)
    return out_wav


def make_tts(cfg, text, out_wav):
    if is_ja(text) and re.search(r"[가-힣]", cfg.get("tts_style") or ""):   # 일본어 나레이션: 한국어 말투 지시 대신 일본어 지시
        cfg = dict(cfg, tts_style="落ち着いた自然な日本語のナレーション。はっきり、聞き取りやすく、少しドキドキ感を込めて。")
    return _make_tts(cfg, text, out_wav)


def _make_tts(cfg, text, out_wav):
    from google.genai import types
    client = _gclient(cfg)
    # 1순위: 새 방식 (3.8 TTS)
    if hasattr(client, "interactions"):
        try:
            return _with_retry(lambda m: _tts_interactions(client, cfg, m, text, out_wav),
                               [m for m in [cfg.get("gemini_tts_model"), "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
                                if m and "3.8" in m] or ["gemini-3.8-flash-tts"])
        except Exception as e:
            first_err = str(e)[:400]
            if "한도" in first_err:
                raise
    else:
        first_err = ""
    # 2순위: 예전 방식 (generate_content) — 3.1 미리보기 목소리 등
    voice = types.SpeechConfig(voice_config=types.VoiceConfig(
        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=cfg.get("tts_voice", "Kore"))))
    style = (cfg.get("tts_style") or "").strip()

    def call(m):
        # 말투 지시는 '읽을 글'과 분리해서 보냄 → 지시문을 소리 내어 읽지 않게
        if style:
            try:
                return client.models.generate_content(
                    model=m, contents=text,
                    config=types.GenerateContentConfig(
                        system_instruction=style + " 아래 글만 그대로 읽고, 이 지시문은 절대 소리 내어 읽지 마세요.",
                        response_modalities=["AUDIO"], speech_config=voice))
            except Exception as e:
                if not any(k in str(e) for k in ("400", "INVALID_ARGUMENT")):
                    raise
        return client.models.generate_content(
            model=m, contents=text,
            config=types.GenerateContentConfig(response_modalities=["AUDIO"], speech_config=voice))

    try:
        r = _with_retry(call, ["gemini-3.1-flash-tts-preview", "gemini-2.5-pro-preview-tts",
                               cfg["gemini_tts_model"], "gemini-3.8-flash-tts"])
    except Exception as e:
        raise RuntimeError(f"[목소리 오류] 새 방식: {first_err}\n예전 방식: {str(e)[:500]}")
    part = r.candidates[0].content.parts[0].inline_data
    data = part.data
    if isinstance(data, str):
        data = base64.b64decode(data)
    mime = (getattr(part, "mime_type", "") or "").lower()
    rate = 24000
    m_rate = re.search(r"rate=(\d+)", mime)
    if m_rate:
        rate = int(m_rate.group(1))
    if data[:4] == b"RIFF":           # 이미 wav 파일로 온 경우
        Path(out_wav).write_bytes(data)
        return out_wav
    if len(data) % 2:                 # 끝에 남는 반쪽 조각(잡음 원인) 버리기
        data = data[:-1]
    with wave.open(str(out_wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(data)
    return out_wav


# ---------------- 연결 시험 ----------------
def list_google_models(cfg):
    client = _gclient(cfg)
    return sorted(m.name.replace("models/", "") for m in client.models.list())
