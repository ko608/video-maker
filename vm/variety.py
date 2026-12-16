"""이야기 다양성 카드 — 대본을 쓸 때마다 무대·관계·사건·열쇠 물건·반전·결말·제목 형식을
제비뽑기로 정해 주고, 최근에 만든 대본과 겹치지 않게 막습니다.

왜 필요한가: AI는 지난번에 무엇을 썼는지 기억하지 못하고, 지시문 속 예시(낡은 공책, 30년 전 비밀,
반찬통, 국밥…)를 매번 다시 꺼내 써서 영상이 '거기서 거기'가 됩니다. 유튜브도 틀에 찍어 낸 듯
비슷한 영상은 수익 창출에서 막습니다. 그래서 뽑기는 AI가 아니라 프로그램이 하고, 최근 기록을 보고 피합니다.

채널 JSON에 "variety": true 가 있는 채널에만 적용됩니다.
"""
import json, random, re
from . import config

STAGES = [
    "아파트 엘리베이터·주차장", "시골 고향집 마루", "병원 대기실·복도", "회사 사무실·회의실", "작은 미용실",
    "시장 골목 가게", "결혼식장 대기실", "장례식장", "은행 창구", "버스·지하철 안", "동네 세탁소",
    "학원·학교 교무실(어른만 등장)", "택배 물류센터", "요양원 면회실", "공원 벤치", "이삿짐 나르는 날의 빈집",
    "동창회 자리", "법률 상담실", "노래교실", "꽃집", "사진관", "공항 출국장", "경로당", "주민센터 창구",
    "건설 현장 사무실", "작은 식당", "명절 큰집 거실", "신혼집", "고시원", "옛날 시골 장터(1970~80년대)",
]
RELATIONS = [
    "시어머니와 며느리", "장인과 사위", "형제(형과 동생)", "자매", "오래된 부부", "재혼 가정의 새엄마와 다 큰 딸",
    "사장과 직원", "신입사원과 깐깐한 상사", "건물주와 세입자", "아파트 이웃", "첫사랑과 재회한 두 사람",
    "할아버지와 다 큰 손자", "동창 친구", "고객과 상담원", "경비원과 입주민", "택배기사와 단골 고객",
    "의사와 오래된 환자의 보호자", "사돈끼리", "헤어진 부부", "아버지와 사위가 될 남자",
]
INCIDENTS = [
    "갑자기 날아든 유산 분배 통보", "계약 직전에 들통난 거짓말", "매일 같은 시간에 걸려 오는 이상한 전화",
    "모두 앞에서 받은 망신", "잘못 배달된 물건 하나", "몰래 하던 아르바이트가 들킴", "가족 단톡방에 잘못 보낸 메시지",
    "누군가 매달 몰래 보내는 돈", "사라진 결혼반지", "건강검진 결과를 숨김", "이사 날짜를 두고 벌어진 다툼",
    "보이스피싱인 줄 알았던 전화", "면접장에서 마주친 옛 사람", "가게를 넘기라는 압박", "명의를 빌려 달라는 부탁",
    "결혼 반대", "정년퇴직 날의 송별회", "도둑으로 몰린 일", "갑자기 끊긴 연락", "통장에서 사라진 돈",
    "선을 넘는 층간소음 시비", "잘못 알려진 소문", "몰래 녹음된 대화", "오래 비워 둔 방 열쇠",
]
OBJECTS = [
    "손목시계", "우산", "라디오", "자전거", "녹음기", "열쇠 꾸러미", "목도리", "안경", "도장", "카세트테이프",
    "합격 통지서", "꽃다발", "영수증 한 장", "휴대폰 속 사진", "택배 상자", "결혼 앨범", "등산화", "만년필",
    "보험 증서", "운동화", "편지", "통장", "반지", "가족사진", "봉투", "신발 한 켤레", "택시 미터기 영수증",
    "목걸이", "약 봉지", "버스 카드", "낡은 지갑", "수첩",
]
TWISTS = [
    ("역할 뒤집기", "무시당하던 사람이 사실은 결정권을 가진 사람이었다 (사장·건물주·심사위원 등)"),
    ("오해 풀림", "악역으로 보이던 사람의 행동이 사실은 주인공을 지키려던 것이었다"),
    ("거짓말 들통", "당당하던 사람의 거짓말이 작은 증거 하나로 모두 앞에서 드러난다"),
    ("사이다 응징", "갑질하던 사람이 자기가 놓은 덫에 스스로 걸린다"),
    ("선택의 반전", "주인공이 모두가 예상한 쪽이 아닌 뜻밖의 선택을 해서 판이 뒤집힌다"),
    ("웃픈 반전", "심각하던 소동의 원인이 알고 보니 어이없고 따뜻한 일이었다"),
    ("편 바꾸기", "주인공을 몰아붙이던 사람이 마지막에 주인공 편에 서서 진짜 악역을 막는다"),
    ("숨은 조력자", "보이지 않게 주인공을 돕던 사람이 따로 있었다 (가까운 사람이 아니라 뜻밖의 사람)"),
    ("시험이었다", "모든 일이 누군가 사람됨을 알아보려고 꾸민 시험이었다"),
    ("과거의 인연", "오래전 일로 두 사람이 이어져 있었다 — 최근 대본에 많이 썼으면 피할 것"),
]
ENDINGS = ["통쾌함", "눈물 나는 화해", "웃음", "뜻밖의 선물", "새 출발", "반성과 사과", "잔잔한 여운", "다음이 궁금한 열린 결말"]
TITLE_FORMS = [
    "이상한 행동 + 왜? (예: ○○가 매주 △△를 들고 오는 이유)",
    "숫자로 시작 (예: 열두 번째 면접에서 생긴 일)",
    "두 사람 대비 (예: 비웃던 사람, 고개 숙인 사람)",
    "결과를 먼저 말하고 궁금증 (예: 그날 이후 사장님은 가게 문을 닫았다)",
    "짧은 대사 인용 하나 — 따옴표 대사는 최근에 많이 썼으면 피할 것",
    "질문형 (예: 당신이라면 이 봉투를 열어 보시겠어요?)",
]
# 최근 제목에 이 말이 2번 넘게 나왔으면 이번에는 쓰지 말라고 막을 말
WATCH_WORDS = ["반찬", "공책", "수첩", "국밥", "식당", "백반", "식권", "도시락", "비밀", "진실", "정체",
               "년 전", "해 전", "외상", "레시피", "장례", "상견례", "봉투", "사장님"]


def _history(limit=15):
    """최근에 만든 대본(밥상류 채널) 기록: [{title, variety, props}]"""
    out = []
    try:
        items = sorted([p for p in config.PROJECTS.iterdir() if (p / "script.json").exists() and not p.name.startswith("_")],
                       key=lambda p: (p / "script.json").stat().st_mtime, reverse=True)
    except Exception:
        return out
    for p in items[:limit * 2]:
        try:
            d = json.loads((p / "script.json").read_text(encoding="utf-8"))
        except Exception:
            continue
        t = (d.get("title_options") or [""])[0] or p.name.split("_", 2)[-1]
        out.append({"title": t, "variety": d.get("variety") or {}, "props": d.get("props", "")})
        if len(out) >= limit:
            break
    return out


def _pick(pool, used, k=1):
    fresh = [x for x in pool if x not in used] or list(pool)
    return random.sample(fresh, k) if k > 1 else random.choice(fresh)


def make_card(channel, follow=False):
    """이번 대본에 쓸 다양성 카드와, 대본 지시문에 붙일 글을 돌려줌. 적용 안 하는 채널이면 (None, "")."""
    if not channel.get("variety"):
        return None, ""
    hist = _history()
    recent = hist[:6]
    used = {k: [h["variety"].get(k) for h in recent if h["variety"].get(k)] for k in
            ("stage", "relation", "incident", "object", "twist", "ending", "title_form")}
    titles = " ".join(h["title"] for h in hist[:10])
    banned = [w for w in WATCH_WORDS if len(re.findall(re.escape(w), titles)) >= 2]
    quotes = len(re.findall(r"[“\"]", " ".join(h["title"] for h in hist[:6]))) // 2
    twist_pool = [t for t in TWISTS if not (t[0] == "과거의 인연" and any(w in banned for w in ("년 전", "해 전", "비밀")))]
    title_pool = [t for t in TITLE_FORMS if not (t.startswith("짧은 대사") and quotes >= 2)]
    twist = _pick(twist_pool, used["twist"])
    card = {
        "stage": _pick(STAGES, used["stage"]),
        "relation": _pick(RELATIONS, used["relation"]),
        "incident": _pick(INCIDENTS, used["incident"]),
        "object": _pick([o for o in OBJECTS if o not in banned], used["object"]),
        "twist": twist[0],
        "ending": _pick(ENDINGS, used["ending"]),
        "title_form": _pick(title_pool, used["title_form"]),
    }
    lines = ["[이번 편 다양성 카드 — 매번 비슷한 이야기가 되지 않도록 프로그램이 뽑은 조건. 대표님 주제와 함께 반드시 지킬 것]"]
    if follow:   # 따라 만들기: 원본 형식은 지키되 소재만 겹치지 않게
        lines.append(f"- 열쇠 물건은 '{card['object']}'(으)로 하고, 아래 '최근 이야기'와 무대·관계·반전이 겹치지 않게 쓴다.")
    else:
        lines += [
            f"- 무대: {card['stage']} (대표님 주제에 무대가 정해져 있으면 주제를 따른다)",
            f"- 관계: {card['relation']}",
            f"- 사건의 씨앗: {card['incident']}",
            f"- 열쇠 물건: {card['object']} — props와 그림에 이 물건을 쓴다",
            f"- 반전 유형: {twist[0]} — {twist[1]}",
            f"- 결말 감정: {card['ending']}",
            f"- 제목 형식: {card['title_form']} — 제목 후보 3개를 모두 이 형식으로",
            "- 위 조건은 이야기 재료일 뿐: 핵심 한 줄(core)로 자연스럽게 묶이는 것이 먼저다. 억지로 끼워 맞춰 이야기가 복잡해지는 조건(사건의 씨앗 등)은 가볍게 쓰거나 빼도 된다. 반전은 반전 유형 하나만.",
        ]
    if banned:
        lines.append("- 이번에 쓰지 말 것(최근 영상에 너무 자주 나옴): " + ", ".join(banned)
                     + " — 제목·나레이션·대사·열쇠 물건 모두에서 피한다")
    if hist:
        lines.append("- [최근 만든 이야기 — 줄거리·반전·물건·제목 모양이 겹치면 안 됨]")
        lines += ["  · " + h["title"][:60] for h in hist[:10]]
    return card, "\n".join(lines)
