"""
부산 자취방 동네 추천 (Streamlit)
실행:  run.bat (Windows) / run_mac.command (macOS)   또는   streamlit run app.py

동작 흐름
  사용자 문장 입력
  -> (AI) Gemini가 '대분류 중요도(0~5)' + '세부 항목 비중(0~5)'을 JSON으로 반환
  -> 세부 항목 점수 → 대분류 점수(묶음 평균) → 종합점수(대분류 가중평균) − 유흥가 감점
  -> 지도(Folium) + 추천 TOP 표 + 동네 상세보기  (세 곳이 '선택한 동네'로 서로 연결됨)

점수 설계 근거 (README 참고)
  - 한국갤럽 '2024 부동산 트렌드' 이사 결정 고려 요인: 교통 52% > 직주근접 47% > 생활편의 40% > 주거환경 쾌적성 23%
  - 비슷한 정보(상가 밀도)를 여러 번 세지 않도록 성격이 비슷한 시설은 합치고, '대분류'로 묶어서 평균
  - 편의시설은 '충분하면 만점'(부산 상위 30% 수준이면 100점), 유흥가(조용함 30점 미만)는 감점
"""
import json
import math
import os

import folium
import pandas as pd
import streamlit as st
from streamlit_folium import st_folium

import transit

st.set_page_config(page_title="부산 자취방 동네 추천", page_icon="🏠", layout="wide")

DATA = os.path.join(os.path.dirname(__file__), "data", "dong_scores.geojson")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

# ---------------- 항목 정의 ----------------
# 키: (화면 이름, 설명, 상세보기에 보여줄 값 열, 기본 비중)
ITEMS = {
    "지하철역": ("지하철역", "가장 가까운 지하철역까지 거리 (가까울수록 높음)", "지하철역거리_km", 3),
    "버스정류장": ("버스정류장", "버스정류장 밀도", "버스정류장", 2),
    "편의점": ("편의점", "편의점 밀도", "편의점", 3),
    "마트슈퍼": ("마트·슈퍼", "슈퍼마켓 밀도", "마트슈퍼", 3),
    "병원약국": ("병원·약국", "병원·의원·약국 밀도", "병원약국", 2),
    "세탁": ("세탁소·빨래방", "세탁소 + 셀프 빨래방 밀도", "세탁", 1),
    "생활용품": ("생활용품·다이소·올리브영", "생활용품점 + 다이소 + 올리브영 밀도", "생활용품", 1),
    "식당": ("식당", "한식·분식·패스트푸드 밀도", "식당", 1),
    "카페": ("카페", "카페 밀도", "카페", 1),
    "헬스장": ("헬스장", "헬스장 밀도", "헬스장", 1),
    "독서실": ("독서실·스터디카페", "독서실·스터디카페 밀도", "독서실", 1),
    "조용함": ("조용함", "술집이 적을수록 높음 (술집 0개 = 100점)", "술집", 1),
    "CCTV": ("CCTV", "방범용 CCTV 밀도", "CCTV", 2),
    "안전비상벨": ("안전비상벨", "길거리 안전비상벨 밀도", "안전비상벨", 1),
    "집값": ("집값(월세 부담)", "원룸(33㎡ 이하) 월세 + 보증금 기회비용(연 5%)이 낮을수록 높음", "월부담_만원", 1),
    "공공시설": ("경찰·소방", "가장 가까운 지구대·파출소(1.5km 이내)와 119안전센터(2km 이내)가 가까울수록 높음", "경찰거리_km", 3),
    "학교": ("학교", "반경 1km 안 초·중·고 수 (6곳 이상이면 만점)", "학교_1km", 1),
    "기피시설": ("기피시설 적음", "반경 500m 모텔·여관 + 반경 1km 장례식장(×3)이 적을수록 높음", "모텔_500m", 3),
    "평지": ("평지(언덕 적음)", "생활권(버스정류장·CCTV 위치) 평균 경사가 낮을수록 높음", "경사도_도", 1),
}
# 합친 항목의 내역 (상세보기에서 무엇이 몇 개인지 보여주기 위함)
BREAKDOWN = {
    "병원약국": [("병원", "병원"), ("약국", "약국")],
    "세탁": [("세탁소", "세탁소"), ("코인세탁", "빨래방")],
    "생활용품": [("생활용품점", "생활용품점"), ("다이소", "다이소"), ("올리브영", "올리브영")],
    "식당": [("한식", "한식"), ("분식", "분식"), ("패스트푸드", "패스트푸드")],
}
# 대분류: (기본 중요도, 포함 항목) — 기본 중요도는 '대중 선호' 기준 (README 근거 참고)
DIMS = {
    "🚇 교통": (5, ["지하철역", "버스정류장"]),
    "🛒 생활인프라": (4, ["편의점", "마트슈퍼", "병원약국", "세탁", "생활용품", "식당", "카페", "헬스장", "독서실"]),
    "🌙 조용함": (4, ["조용함"]),
    "🛡️ 안전": (3, ["CCTV", "안전비상벨"]),
    "⛰️ 평지": (3, ["평지"]),
    "💰 집값": (4, ["집값"]),
    "🏛️ 주변시설": (2, ["공공시설", "학교", "기피시설"]),
}
DIM_KEY = {d: d.split(" ", 1)[1] for d in DIMS}          # "🚇 교통" -> "교통"
# '충분하면 만점' 적용 항목: 부산 상위 30% 수준(백분위 70)이면 100점
SATURATE = {"버스정류장", "편의점", "마트슈퍼", "병원약국", "세탁", "생활용품", "식당", "카페",
            "헬스장", "독서실", "CCTV", "안전비상벨"}
SAT_LEVEL = 70
QUIET_LIMIT, QUIET_PENALTY = 30, 0.5   # 조용함 30점 미만이면 (30-조용함)×0.5 감점 (최대 15점)
WALK_M_PER_MIN = 67                    # 보통 걸음 약 4km/h


@st.cache_data
def load(mtime):
    # mtime: 데이터 파일 수정 시각. 파일이 바뀌면 캐시를 새로 읽도록 인자로 넘김
    with open(DATA, encoding="utf-8") as f:
        gj = json.load(f)
    df = pd.DataFrame([ft["properties"] for ft in gj["features"]])
    geoms = {ft["properties"]["emdcd"]: ft["geometry"] for ft in gj["features"]}
    return df, geoms


@st.cache_resource
def load_transit(_df):
    stn = transit.load_stations()
    return stn, transit.build_graph(stn), transit.places(_df, stn)


def to_geojson(df, geoms, cols):
    feats = [{"type": "Feature", "geometry": geoms[r["emdcd"]],
              "properties": {c: r[c] for c in cols}} for _, r in df.iterrows()]
    return {"type": "FeatureCollection", "features": feats}


def default_key():
    """API 키 기본값: .streamlit/secrets.toml → 환경변수 GEMINI_API_KEY 순서로 찾음."""
    try:
        k = st.secrets.get("GEMINI_API_KEY", "")
        if k:
            return k
    except Exception:  # secrets.toml 파일이 없으면 예외가 날 수 있음
        pass
    return os.environ.get("GEMINI_API_KEY", "")


def grade(score):
    """0~100 점수를 누구나 바로 이해할 수 있는 등급으로."""
    if score >= 80:
        return "🟢 아주 좋음"
    if score >= 60:
        return "🟢 좋음"
    if score >= 40:
        return "🟡 보통"
    if score >= 20:
        return "🟠 부족"
    return "🔴 매우 부족"


def rank_text(pct_from_top):
    """'상위 98%'처럼 어색한 표현 대신, 아래쪽이면 '하위 N%'로 보여줌."""
    p = max(1, round(pct_from_top))
    return f"상위 {p}%" if p <= 50 else f"하위 {max(1, 100 - p)}%"


def metric(col, label, value, note):
    """화살표 없는 설명용 metric (Streamlit 옛 버전에서도 동작하게)."""
    try:
        col.metric(label, value, note, delta_color="off", delta_arrow="off")
    except TypeError:
        col.metric(label, value, note, delta_color="off")


def vs_mean(r):
    """부산 평균과 비교한 자연스러운 표현"""
    if r >= 1.15:
        return f"부산 평균보다 {r:.1f}배 많음"
    if r >= 0.85:
        return "부산 평균 수준"
    return f"부산 평균보다 {round((1 - r) * 100)}% 적음"


def price_txt(r, short=False):
    """시세 문구 (만원): 월세 보증금/월세 · 전세. 거래가 적은 동은 구 전체 중앙값(*)."""
    j = int(r["전세"])
    jt = f"{j / 10000:.1f}억" if j >= 10000 else f"{j:,}만"
    star = "*" if r["시세기준"] == "구" else ""
    if short:
        return f"{int(r['월세보증금'])}/{int(r['월세'])} · 전세 {jt}{star}"
    return f"월세 {int(r['월세보증금'])}/{int(r['월세'])}만 · 전세 {jt}{star}"


def walk(km):
    return f"도보 약 {max(1, round(km * 1000 / WALK_M_PER_MIN))}분"


def default_dims():
    return {DIM_KEY[d]: float(v[0]) for d, v in DIMS.items()}


def default_items():
    return {k: float(v[3]) for k, v in ITEMS.items()}


def half(v):
    """0~5 사이, 0.5 단위로 맞춤."""
    return max(0.0, min(5.0, round(float(v) * 2) / 2))


# ---------------- AI: 문장 -> 대분류 중요도 + 세부 비중 ----------------
def ai_weights(text, api_key):
    from google import genai

    client = genai.Client(api_key=api_key)
    dim_desc = "\n".join(f'- "{DIM_KEY[d]}" (기본 {v[0]}): ' + ", ".join(ITEMS[k][0] for k in v[1]) for d, v in DIMS.items())
    item_desc = "\n".join(f'- "{k}" (기본 {v[3]}): {v[0]} – {v[1]}' for k, v in ITEMS.items())
    prompt = f"""너는 자취방 동네 추천 앱의 조건 해석기야.
기본값은 '보통 사람들이 중시하는 기준'(교통 > 생활인프라·조용함 > 안전)이야.
사용자 문장을 읽고 **언급된 부분만** 기본값에서 조정해. 언급이 없으면 기본값을 그대로 둬.

[대분류 중요도 0~5]
{dim_desc}
- 0.5 단위로 정해. 강하게 원하면 5, 조금 원하면 3.5~4, 상관없다/싫다고 하면 0. 예) "번화가·술집 많은 곳이 좋아" → 조용함 0
- "언덕·오르막·계단이 싫다/평지가 좋다" → 평지 5
- "싼 곳·월세 부담 적게·가성비" → 집값 5 / "경찰서·파출소 가까이, 모텔·장례식장 없는 곳" → 주변시설 높게 + 해당 항목 5

[세부 항목 비중 0~5] (같은 대분류 안에서 무엇을 더 볼지)
{item_desc}
- 사용자가 특정 시설을 콕 집어 말하면 그 항목을 5로. (다이소·올리브영은 "생활용품", 한식·분식·치킨은 "식당", 약국은 "병원약국", 빨래방은 "세탁")

[지역 범위] 문장에 특정 지역·랜드마크 '근처'에 살고 싶다는 말이 있으면 아래 장소 목록에서 가장 맞는 이름 하나를 골라 "area"에 넣어. 없으면 null.
- radius_km: 구 이름이면 0, 그 외엔 문장에 거리가 있으면 그 값, 없으면 1.5
[통근·통학] "OO까지 30분 이내"처럼 목적지와 시간이 있으면 "commute"에 목적지(장소 목록의 이름)와 분을 넣어. 없으면 null.
- 목록에 없는 곳은 지어내지 말고 null.
장소 목록: {", ".join(PLACE_NAMES)}

사용자 문장: "{text}"

반드시 JSON 하나만 출력해. 형식:
{{"dims": {{"교통": 숫자, ...}}, "items": {{"항목키": 숫자, ...}},
 "area": {{"name": "장소", "radius_km": 숫자}} 또는 null, "commute": {{"dest": "장소", "minutes": 정수}} 또는 null,
 "reason": "무엇을 어떻게 바꿨는지 한두 문장"}}"""
    resp = client.models.generate_content(
        model=MODEL, contents=prompt,
        config={"response_mime_type": "application/json", "temperature": 0.2},
    )
    data = json.loads(resp.text)
    dims, items = default_dims(), default_items()
    for k, v in (data.get("dims") or {}).items():
        if k in dims:
            dims[k] = half(v)
    for k, v in (data.get("items") or {}).items():
        if k in items:
            items[k] = half(v)
    area, com = data.get("area") or None, data.get("commute") or None
    area = (area["name"], float(area.get("radius_km") or 1.5)) if area and area.get("name") in PLACES else None
    com = (com["dest"], int(com.get("minutes") or 30)) if com and com.get("dest") in PLACES and PLACES[com["dest"]][0] else None
    return dims, items, data.get("reason", ""), area, com


RULES = {
    "CCTV": ["cctv", "방범"], "안전비상벨": ["비상벨"],
    "버스정류장": ["버스"], "지하철역": ["지하철", "역세권", "역 가까"],
    "편의점": ["편의점"], "마트슈퍼": ["마트", "슈퍼", "장보"],
    "생활용품": ["다이소", "올리브영", "올영", "화장품", "생활용품"],
    "세탁": ["세탁소", "드라이", "빨래", "코인세탁"],
    "식당": ["한식", "밥집", "백반", "국밥", "분식", "김밥", "떡볶이", "치킨", "피자", "버거", "식당", "맛집"],
    "카페": ["카페", "커피"], "병원약국": ["병원", "의원", "약국"],
    "헬스장": ["헬스", "운동", "pt"], "독서실": ["독서실", "스터디", "공부"],
    "공공시설": ["경찰", "파출소", "지구대", "소방"], "학교": ["학교"], "기피시설": ["모텔", "여관", "장례", "기피"],
}
DIM_RULES = {"안전": ["안전", "밤길", "치안", "무서"], "교통": ["교통", "지하철", "버스", "역세권"],
             "조용함": ["조용", "소음", "시끄", "한적"], "생활인프라": ["인프라", "편의시설", "생활편의"],
             "평지": ["언덕", "오르막", "경사", "평지", "계단", "산복도로"],
             "집값": ["저렴", "싼 ", "싸고", "싼곳", "가성비", "월세", "집값", "보증금", "전세"],
             "주변시설": ["경찰", "파출소", "지구대", "소방", "모텔", "장례", "기피", "학교"]}


def rule_weights(text):
    """API 키가 없거나 오류가 날 때 쓰는 간단한 키워드 규칙 (비교용 기준선)."""
    t = text.lower()
    dims, items = default_dims(), default_items()
    for d, kws in DIM_RULES.items():
        if any(kw in t for kw in kws):
            dims[d] = 5.0
    for k, kws in RULES.items():
        if any(kw in t for kw in kws):
            items[k] = 5.0
    if any(kw in t for kw in ["번화가", "술집 많", "놀기 좋", "핫플"]):
        dims["조용함"] = 0.0
    # 장소: 문장에 나온 가장 긴 장소 이름 / 'N분' 이 있으면 통근 조건
    import re
    hits = sorted([n for n in PLACES if len(n) >= 2 and n in text], key=len, reverse=True)
    mm = re.search(r"(\d+)\s*분", text)
    com = (hits[0], int(mm.group(1))) if hits and mm and PLACES[hits[0]][0] else None
    area = (hits[0], 0.0 if PLACES[hits[0]][2] == "구" else 1.5) if hits and not com else None
    return dims, items, "키워드 규칙으로 해석했어요 (AI 미사용).", area, com


def dong_facts(row):
    """설명·비교에 쓰는 동네의 핵심 사실 (숫자는 모두 데이터에서 가져옴)."""
    return {
        "동네": row["name"], "종합점수": float(row["종합점수"]),
        "대분류점수": {DIM_KEY[d]: float(row[f"{DIM_KEY[d]}_대분류"]) for d in DIMS},
        # AI가 점수 등급을 잘못 말하지 않도록 등급 이름도 함께 전달
        "대분류등급": {DIM_KEY[d]: grade(float(row[f"{DIM_KEY[d]}_대분류"]))[2:] for d in DIMS},
        "지하철역까지_km": float(row["지하철역거리_km"]), "버스정류장": int(row["버스정류장"]),
        "편의점": int(row["편의점"]), "마트슈퍼": int(row["마트슈퍼"]), "병원약국": int(row["병원약국"]),
        "세탁소빨래방": int(row["세탁"]), "식당": int(row["식당"]), "카페": int(row["카페"]),
        "반경1km_다이소": int(row["다이소_1km"]), "반경1km_올리브영": int(row["올리브영_1km"]),
        "술집": int(row["술집"]), "CCTV": int(row["CCTV"]), "안전비상벨": int(row["안전비상벨"]),
        "유흥가감점": float(row["감점"]),
        "생활권평균경사_도": float(row["경사도_도"]), "생활권고도_m": float(row["고도_m"]),
        "원룸월세_보증금_만원": int(row["월세보증금"]), "원룸월세_만원": int(row["월세"]), "원룸전세_만원": int(row["전세"]),
        "시세기준": "동 실거래 중앙값" if row["시세기준"] == "동" else "거래가 적어 구 전체 중앙값",
        "가장가까운_지구대파출소_km": float(row["경찰거리_km"]), "가장가까운_119안전센터_km": float(row["소방거리_km"]),
        "반경1km_학교": int(row["학교_1km"]), "반경500m_모텔여관": int(row["모텔_500m"]), "반경1km_장례식장": int(row["장례식장_1km"]),
    }


def explain_rule(row):
    """API 키가 없을 때 쓰는 규칙 기반 요약 (강점 2개 + 아쉬운 점)."""
    dims = {DIM_KEY[d]: float(row[f"{DIM_KEY[d]}_대분류"]) for d in DIMS}
    order = sorted(dims.items(), key=lambda x: -x[1])
    say = {
        "교통": f"지하철역까지 {row['지하철역거리_km']}km({walk(row['지하철역거리_km'])})",
        "생활인프라": f"편의점 {int(row['편의점'])}곳·마트 {int(row['마트슈퍼'])}곳 등 생활시설",
        "조용함": f"술집 {int(row['술집'])}곳으로 조용한 편",
        "안전": f"방범 CCTV {int(row['CCTV'])}대",
        "평지": f"평균 경사 {row['경사도_도']}°로 평탄한 편",
        "집값": f"원룸 {price_txt(row)}로 저렴한 편",
        "주변시설": f"지구대·파출소 {row['경찰거리_km']}km, 모텔 {int(row['모텔_500m'])}곳(500m)",
    }
    weak_say = {"교통": "대중교통이 불편한 편", "생활인프라": "생활시설이 적은 편",
                "조용함": f"술집이 {int(row['술집'])}곳으로 밤에 시끄러울 수 있음", "안전": "방범 시설이 적은 편",
                "평지": f"평균 경사 {row['경사도_도']}°로 언덕이 많은 편",
                "집값": f"원룸 {price_txt(row)}로 비싼 편",
                "주변시설": "치안시설이 멀거나 모텔·장례식장이 가까운 편"}
    good = [f"{say[k]} ({grade(v)[2:]})" for k, v in order[:2] if v >= 60]
    weak = [f"{weak_say[k]} ({v:.0f}점)" for k, v in order if v < 50]
    lines = [f"**{row['name']}** — 종합 {row['종합점수']}점 ({grade(row['종합점수'])[2:]})"]
    lines.append("- 👍 강점: " + (" / ".join(good) if good else "두드러진 강점은 없어요"))
    lines.append("- 👀 아쉬운 점: " + (" / ".join(weak) if weak else "크게 부족한 항목이 없어요"))
    if row["감점"] > 0:
        lines.append(f"- 🍺 유흥가 감점 −{row['감점']}점")
    return "\n".join(lines)


@st.cache_data(show_spinner=False)
def explain_ai(facts_json, wish, api_key):
    """Gemini가 데이터(사실)만 근거로 추천 이유를 2~3문장으로 설명."""
    from google import genai

    client = genai.Client(api_key=api_key)
    prompt = f"""너는 자취방 동네 추천 앱의 설명 도우미야.
아래 '동네 데이터'에 있는 숫자만 근거로, 이 동네를 2~3문장의 친근한 한국어로 설명해.
- 사용자가 원한 조건과 연결해서 강점 1~2개, 주의할 점 1개를 말해.
- 데이터에 없는 사실(학교 이름, 상권 이름 등)은 절대 지어내지 마. 시세는 '원룸 실거래 중앙값'이라고 말해.
- 점수 등급은 '대분류등급'에 적힌 표현을 그대로 써. (80 이상 아주 좋음, 60 이상 좋음, 40 이상 보통, 그 아래는 부족)

사용자가 원한 조건: "{wish}"
동네 데이터: {facts_json}"""
    resp = client.models.generate_content(model=MODEL, contents=prompt, config={"temperature": 0.3})
    return resp.text.strip()


# ---------------- 데이터 준비 ----------------
gdf, geoms = load(os.path.getmtime(DATA))
STATIONS, GRAPH, PLACES = load_transit(gdf)
PLACE_NAMES = list(PLACES)

for key, val in [("dims", default_dims()), ("item_ws", default_items()), ("reason", ""), ("ver", 0),
                 ("focus", False), ("tv", 0), ("area", None), ("com", None)]:
    if key not in st.session_state:
        st.session_state[key] = val

# ---------------- 사이드바 ----------------
with st.sidebar:
    st.subheader("설정")
    api_key = st.text_input("Gemini API 키", type="password", value=default_key())
    if not api_key:
        st.caption("키가 없으면 키워드 규칙 방식으로 동작해요. "
                   "무료 키 발급: [Google AI Studio](https://aistudio.google.com/apikey) "
                   "(입력한 키는 저장되지 않아요)")
    use_ai = st.toggle("AI로 문장 해석하기", value=bool(api_key))
    gu = st.multiselect("구 필터 (비우면 부산 전체)", sorted(gdf["sggnm"].unique()))
    v0 = st.session_state.ver
    st.markdown("**📍 지역 범위** (AI가 문장에서 찾아 줘요)")
    a0 = st.session_state.area
    area_nm = st.selectbox("이 근처만", ["(제한 없음)"] + PLACE_NAMES,
                           index=(PLACE_NAMES.index(a0[0]) + 1) if a0 else 0, key=f"area_{v0}")
    area_km = st.slider("반경 (km, 구는 무시)", 0.5, 5.0, float(a0[1]) if a0 and a0[1] else 1.5, 0.5, key=f"ak_{v0}")
    st.markdown("**⏱️ 통근·통학 시간** (지하철+도보 추정)")
    c0 = st.session_state.com
    com_opts = [n for n in PLACE_NAMES if PLACES[n][0] is not None]
    com_nm = st.selectbox("목적지", ["(없음)"] + com_opts,
                          index=(com_opts.index(c0[0]) + 1) if c0 else 0, key=f"com_{v0}")
    com_min = st.slider("최대 (분)", 10, 90, int(c0[1]) if c0 else 30, 5, key=f"cm_{v0}")
    topn = st.slider("추천 개수", 3, 20, 10)
    if st.button("↺ 기본값(대중 선호)으로 되돌리기"):
        st.session_state.dims, st.session_state.item_ws = default_dims(), default_items()
        st.session_state.reason = ""
        st.session_state.area = st.session_state.com = None
        st.session_state.ver += 1
        st.rerun()

# ---------------- 본문 ----------------
st.title("🏠 부산 자취방 동네 추천")
st.caption("공공데이터(CCTV·안전비상벨·버스·지하철·상가정보) + 생성형 AI(Gemini)로 "
           "원하는 조건에 맞는 부산 206개 행정동을 찾아줘요.")

text = st.text_area(
    "어떤 동네를 원하세요?",
    "지하철역 가깝고 조용한 동네면 좋겠어. 편의점이랑 빨래방은 가까웠으면 하고, 밤길도 안전했으면 해.",
    height=80,
)

if st.button("🔍 추천받기", type="primary"):
    try:
        if use_ai and api_key:
            with st.spinner("AI가 조건을 해석하는 중..."):
                d, it, r, ar, cm = ai_weights(text, api_key)
        else:
            d, it, r, ar, cm = rule_weights(text)
    except Exception as e:  # 무료 등급 한도 초과 등
        st.warning(f"AI 호출 실패 → 키워드 규칙으로 대체했어요. ({e})")
        d, it, r, ar, cm = rule_weights(text)
    st.session_state.area, st.session_state.com = ar, cm
    st.session_state.dims, st.session_state.item_ws, st.session_state.reason = d, it, r
    st.session_state.ver += 1
    st.rerun()   # 사이드바(지역·통근)에도 바로 반영

# ---------------- 중요도 (대분류) ----------------
st.markdown("#### 무엇을 중요하게 볼까요? (0 = 상관없음, 5 = 아주 중요, 0.5 단위)")
if st.session_state.reason:
    st.info("💡 " + st.session_state.reason)
v = st.session_state.ver
dim_w = {}
dcols = st.columns(len(DIMS))
for c, (dname, (dflt, keys)) in zip(dcols, DIMS.items()):
    dk = DIM_KEY[dname]
    dim_w[dk] = c.slider(dname, 0.0, 5.0, half(st.session_state.dims.get(dk, dflt)), step=0.5, key=f"d_{dk}_{v}",
                         help="포함 항목: " + ", ".join(ITEMS[k][0] for k in keys))

item_w = {}
with st.expander("⚙️ 세부 항목 비중 조절 (같은 분류 안에서 무엇을 더 볼지)", expanded=False):
    icols = st.columns(3)
    i = 0
    for dname, (_, keys) in DIMS.items():
        if len(keys) == 1:
            item_w[keys[0]] = 1
            continue
        with icols[i % 3]:
            st.markdown(f"**{dname}**")
            for k in keys:
                item_w[k] = st.slider(ITEMS[k][0], 0.0, 5.0, half(st.session_state.item_ws.get(k, ITEMS[k][3])),
                                      step=0.5, key=f"i_{k}_{v}", help=ITEMS[k][1])
        i += 1

# ---------------- 점수 계산 ----------------
allv = gdf.copy()


def eff(k):
    """계산에 쓰는 항목 점수: 편의시설류는 '충분하면 만점'(백분위 70 이상 = 100점)."""
    s = allv[f"{k}_점수"].astype(float)
    return (s / SAT_LEVEL * 100).clip(upper=100) if k in SATURATE else s


for dname, (_, keys) in DIMS.items():
    dk = DIM_KEY[dname]
    ws = {k: item_w.get(k, 1) for k in keys}
    if sum(ws.values()) == 0:
        ws = {k: 1 for k in keys}
    allv[f"{dk}_대분류"] = (sum(eff(k) * w for k, w in ws.items()) / sum(ws.values())).round(1)

total_w = sum(dim_w.values()) or 1
base = sum(allv[f"{dk}_대분류"] * w for dk, w in dim_w.items()) / total_w
# 유흥가 감점: 조용함을 0으로 두지 않았다면, 술집이 아주 많은 동네는 다른 점수로 메꿀 수 없게 감점
allv["감점"] = ((QUIET_LIMIT - allv["조용함_점수"]).clip(lower=0) * QUIET_PENALTY).round(1) if dim_w.get("조용함", 0) > 0 else 0.0
allv["종합점수"] = (base - allv["감점"]).clip(0, 100).round(1)
allv["부산순위"] = allv["종합점수"].rank(ascending=False, method="min").astype(int)

allv["후보"] = allv["sggnm"].isin(gu) if gu else True
limits = []
if area_nm != "(제한 없음)":
    la, lo, kind = PLACES[area_nm]
    if kind == "구":
        allv["후보"] &= allv["sggnm"] == area_nm
        limits.append(f"📍 {area_nm}")
    else:
        allv["후보"] &= transit.within_km(allv, la, lo, area_km)
        limits.append(f"📍 {area_nm} 반경 {area_km}km")
if com_nm != "(없음)":
    la, lo, _ = PLACES[com_nm]
    allv["통근_분"] = transit.commute_minutes(allv, STATIONS, GRAPH, la, lo)
    allv["후보"] &= allv["통근_분"] <= com_min
    limits.append(f"⏱️ {com_nm}까지 {com_min}분 이내")
if not allv["후보"].any():
    st.warning("조건에 맞는 동네가 없어서 범위 제한을 풀고 보여줘요. 반경이나 시간을 늘려 보세요.")
    allv["후보"] = allv["sggnm"].isin(gu) if gu else True
    limits = []
view = allv[allv["후보"]].copy()
view["순위"] = view["종합점수"].rank(ascending=False, method="min").astype(int)
allv["순위"] = view["순위"]
top = view.sort_values("종합점수", ascending=False).head(topn).reset_index(drop=True)
used_dims = [dk for dk, w in dim_w.items() if w > 0]

if gu or limits:
    conds = ([f"구 필터({', '.join(gu)})"] if gu else []) + limits
    st.caption(f"🗺️ 지도는 부산 전체를 보여주고, {' · '.join(conds)} 조건에 맞는 **{len(view)}개 동**만 색칠해서 추천해요. "
               "회색 동네는 조건 밖이에요.")

# ---------------- '선택한 동네' 하나로 지도·TOP 표·상세보기를 연결 ----------------
# 조건(필터·중요도)이 바뀌면 선택을 새 1위 동네로 돌려놓고, 지도도 전체 보기로 되돌림
sig = str(abs(hash((tuple(gu), area_nm, area_km, com_nm, com_min, tuple(sorted(dim_w.items())), tuple(sorted(item_w.items())), topn))))
if st.session_state.get("sig") != sig:
    st.session_state.sig = sig
    st.session_state.pick = top["name"].iloc[0]
    st.session_state.focus = False
    st.session_state.last_clicked = None
    st.session_state.last_table_row = None
    st.session_state.shown_pick = None
    st.session_state.src = "reset"

# TOP 표에서 행을 골랐으면 그 동네를 선택 (표는 아래에서 그리지만, 선택값은 이번 실행 시작 때 이미 들어와 있음)
table_key = f"top_{sig}_{st.session_state.tv}"
tsel = st.session_state.get(table_key)
rows_sel = (tsel or {}).get("selection", {}).get("rows", []) if isinstance(tsel, dict) or hasattr(tsel, "get") else []
if rows_sel:
    r0 = rows_sel[0]
    if r0 != st.session_state.get("last_table_row") and r0 < len(top):
        st.session_state.last_table_row = r0
        st.session_state.pick = top["name"].iloc[r0]
        st.session_state.focus = True
        st.session_state.src = "table"

pick_now = st.session_state.get("pick", top["name"].iloc[0])
if pick_now not in set(allv["name"]):
    pick_now = st.session_state.pick = top["name"].iloc[0]


def map_view(df):
    """보여줄 범위(경계 상자)에 맞는 지도 중심과 확대 수준을 계산."""
    x0, x1, y0, y1 = df["minx"].min(), df["maxx"].max(), df["miny"].min(), df["maxy"].max()
    span = max(x1 - x0, (y1 - y0) * 1.25, 0.01)
    return [(y0 + y1) / 2, (x0 + x1) / 2], int(max(9, min(15, math.floor(math.log2(360 * 1.8 / span)))))


left, right = st.columns([3, 2])
with left:
    hc1, hc3, hc2 = st.columns([3, 1, 1])
    color_on = hc3.toggle("🎨 색상", value=True, help="지도 전체의 점수 색칠을 한 번에 켜고 끄기")
    hc1.caption("💡 지도에서 동네를 **클릭**하거나 오른쪽 **TOP 표에서 행을 고르면**, 지도에 파란 테두리로 표시되고 "
                "아래 '동네 상세보기'도 그 동네로 바뀌어요.")
    if hc2.button("🗺️ 전체 보기"):
        st.session_state.focus = False
        st.rerun()

    sel_row = allv[allv["name"] == pick_now].iloc[0]
    if st.session_state.focus:      # 고른 동네로 확대
        center, zoom = [sel_row["mk_lat"], sel_row["mk_lon"]], 13
    else:                           # 구 필터가 있으면 그 구, 없으면 부산 전체
        center, zoom = map_view(view if (gu or limits) else allv)
    m = folium.Map(location=center, zoom_start=zoom, tiles="OpenStreetMap", zoom_control="bottomleft")
    if color_on:
      folium.Choropleth(
        geo_data=to_geojson(view, geoms, ["emdcd", "name", "종합점수"]), data=view, columns=["emdcd", "종합점수"],
        key_on="feature.properties.emdcd", fill_color="YlGn", fill_opacity=0.75,
        line_opacity=0.3, legend_name="종합점수 (0~100)",
    ).add_to(m)
    else:   # 색칠 끔: 동 경계선만
        folium.GeoJson(to_geojson(allv, geoms, ["emdcd"]),
                       style_function=lambda f: {"fillOpacity": 0, "color": "#555", "weight": 0.6}).add_to(m)
    out_df = allv[~allv["후보"]]
    if color_on and not out_df.empty:   # 조건 밖 동네는 회색
        folium.GeoJson(
            to_geojson(out_df, geoms, ["emdcd", "name"]),
            style_function=lambda f: {"fillColor": "#9e9e9e", "color": "#757575", "weight": 0.5, "fillOpacity": 0.35},
        ).add_to(m)
    # 맨 위 투명 레이어: 모든 동에 툴팁 + 클릭 감지
    allv["추천순위"] = allv["순위"].apply(lambda x: f"{int(x)}위" if pd.notna(x) else "조건 밖")
    allv["시세"] = allv.apply(price_txt, axis=1)
    tip = ["name", "시세", "종합점수"]
    folium.GeoJson(
        to_geojson(allv, geoms, ["emdcd"] + tip),
        style_function=lambda f: {"fillOpacity": 0, "weight": 0},
        highlight_function=lambda f: {"weight": 3, "color": "#1565c0", "fillOpacity": 0.1},
        tooltip=folium.GeoJsonTooltip(fields=tip, aliases=["동네", "원룸 시세", "종합점수"], labels=True, sticky=False,
            style="padding:2px 6px;font-size:12px;line-height:1.3;"),
    ).add_to(m)
    # 선택한 동네: 파란 굵은 테두리
    folium.GeoJson(
        to_geojson(allv[allv["name"] == pick_now], geoms, ["emdcd", "name"]),
        style_function=lambda f: {"fillColor": "#1e88e5", "color": "#0d47a1", "weight": 4, "fillOpacity": 0.25},
        tooltip=f"선택: {pick_now}",
    ).add_to(m)
    out = st_folium(m, key=f"map_{sig}_{pick_now}_{st.session_state.focus}_{color_on}", height=560,
                    use_container_width=True, returned_objects=["last_active_drawing"])
    clicked = ((out or {}).get("last_active_drawing") or {}).get("properties", {}).get("name")
    if clicked and clicked != st.session_state.get("last_clicked"):
        st.session_state.last_clicked = clicked
        if clicked != pick_now:
            st.session_state.pick = clicked
            st.session_state.focus = True
            st.session_state.src = "map"
            st.session_state.tv += 1          # TOP 표의 이전 체크 표시를 지움
            st.session_state.last_table_row = None
            st.rerun()            # 선택 테두리·상세보기를 바로 반영

with right:
    st.markdown(f"#### 추천 TOP {topn}")
    st.caption("행을 클릭하면 지도와 상세보기가 그 동네로 바뀌어요.")
    top["시세"] = top.apply(lambda r: price_txt(r, short=True), axis=1)
    show_cols = ["순위", "name", "시세", "종합점수"] + (["통근_분"] if "통근_분" in top else []) + [f"{dk}_대분류" for dk in used_dims]
    show = top[show_cols].rename(columns={"name": "동네", "시세": "원룸 시세(만원)", "통근_분": f"{com_nm}까지(분)", **{f"{dk}_대분류": dk for dk in used_dims}})
    st.dataframe(show, hide_index=True, width="stretch", key=table_key,
                 on_select="rerun", selection_mode="single-row")

# ---------------- 동네 상세보기 ----------------
st.markdown("#### 🔎 동네 상세보기")
options = top["name"].tolist() + sorted(set(view["name"]) - set(top["name"])) + sorted(set(allv["name"]) - set(view["name"]))
if st.session_state.get("pick") not in options:
    st.session_state.pick = options[0]
pick = st.selectbox("자세히 볼 동네 (추천 순서 → 나머지 후보 → 조건 밖)", options, key="pick")
row = allv[allv["name"] == pick].iloc[0]

st.markdown(f"**{pick}** · 🏷️ 원룸 시세 {price_txt(row)} "
            f"<span style='color:gray;font-size:0.85em'>(국토부 실거래가, 전용 33㎡ 이하 최근 1년 중앙값"
            f"{' · *거래가 적어 구 전체 값' if row['시세기준'] == '구' else ''})</span>", unsafe_allow_html=True)
c1, c2, c3 = st.columns(3)
metric(c1, "종합점수", f"{row['종합점수']}점", grade(row["종합점수"]))
if row["후보"]:
    metric(c2, "추천 순위", f"{int(row['순위'])}위 / {len(view)}곳", "추천 후보")
else:
    metric(c2, "추천 순위", "조건 밖", "구·지역·통근 조건 밖이라 추천에서 빠짐")
metric(c3, "부산 전체 순위", f"{int(row['부산순위'])}위 / {len(allv)}개 동",
       "부산 " + rank_text(row["부산순위"] / len(allv) * 100))
if row["감점"] > 0:
    st.warning(f"🍺 유흥가 감점 −{row['감점']}점: 술집이 {int(row['술집'])}개로 부산에서 많은 편이라 "
               f"(조용함 {row['조용함_점수']}점 < {QUIET_LIMIT}점) 다른 점수로 메꾸지 못하게 감점했어요.")

# 추천 이유 설명 (AI 또는 규칙 기반)
with st.container(border=True):
    st.markdown("**💬 이 동네 한마디**")
    st.markdown(explain_rule(row))
    if use_ai and api_key:
        if st.button("✨ AI에게 자세한 설명 듣기", key=f"ex_{pick}"):
            try:
                with st.spinner("AI가 이 동네를 설명하는 중..."):
                    st.session_state[f"ex_txt_{pick}"] = explain_ai(
                        json.dumps(dong_facts(row), ensure_ascii=False), text, api_key)
            except Exception as e:
                st.session_state[f"ex_txt_{pick}"] = f"(AI 설명 실패: {e})"
        if st.session_state.get(f"ex_txt_{pick}"):
            st.info("🤖 " + st.session_state[f"ex_txt_{pick}"])
    else:
        st.caption("API 키를 넣으면 AI가 내 조건에 맞춰 더 자세히 설명해 줘요.")

# 대분류 요약
scols = st.columns(len(DIMS))
for c, dname in zip(scols, DIMS):
    dk = DIM_KEY[dname]
    metric(c, dname, f"{row[f'{dk}_대분류']:.0f}점", f"{grade(row[f'{dk}_대분류'])} · 중요도 {dim_w.get(dk, 0)}")

rows = []
for dname, (_, keys) in DIMS.items():
    for k in keys:
        label, _, cnt_col, _ = ITEMS[k]
        if f"{k}_점수" not in row:
            continue
        raw = float(row[f"{k}_점수"])
        sc = min(100.0, raw / SAT_LEVEL * 100) if k in SATURATE else raw
        if k == "지하철역":
            here, avg = f"{row[cnt_col]}km ({walk(row[cnt_col])})", f"{allv[cnt_col].mean():.1f}km"
            note = grade(sc)
        elif k == "집값":
            here = price_txt(row) + f" (월 부담 {row['월부담_만원']}만)"
            avg = f"월 부담 {allv['월부담_만원'].mean():.1f}만"
            note = grade(sc)
        elif k == "공공시설":
            here = f"지구대·파출소 {row['경찰거리_km']}km · 119안전센터 {row['소방거리_km']}km"
            avg = f"{allv['경찰거리_km'].mean():.1f}km · {allv['소방거리_km'].mean():.1f}km"
            note = grade(sc)
        elif k == "학교":
            here, avg, note = f"반경 1km {int(row['학교_1km'])}곳", f"{allv['학교_1km'].mean():.1f}곳", grade(sc)
        elif k == "기피시설":
            here = f"모텔·여관 {int(row['모텔_500m'])}곳(500m) · 장례식장 {int(row['장례식장_1km'])}곳(1km)"
            avg = f"{allv['모텔_500m'].mean():.0f}곳 · {allv['장례식장_1km'].mean():.1f}곳"
            note = grade(sc)
        elif k == "평지":
            here = f"평균 경사 {row[cnt_col]}° · 고도 {int(row['고도_m'])}m"
            avg = f"경사 {allv[cnt_col].mean():.1f}°"
            note = grade(sc)
        elif k == "조용함":
            here, avg = f"술집 {int(row[cnt_col])}개", f"술집 {allv[cnt_col].mean():.0f}개"
            note = grade(sc)
        else:
            # 점수는 '면적당 밀도' 기준이라, 개수와 함께 1km²당 개수를 보여줘야 평균과 비교가 맞음
            area = max(float(row["area_km2"]), 0.05)
            dens_all = allv[cnt_col] / allv["area_km2"].clip(lower=0.05)
            mean = dens_all.mean()
            ratio = (row[cnt_col] / area) / mean if mean > 0 else 0
            here = f"{int(row[cnt_col])}개 (1km²당 {row[cnt_col] / area:.1f})"
            avg = f"1km²당 {mean:.1f}"
            note = f"{grade(sc)} · {vs_mean(ratio)}" if row[cnt_col] > 0 else "🔴 없음"
        detail_txt = ""
        if k in BREAKDOWN:
            detail_txt = " · ".join(f"{name} {int(row[col])}" for col, name in BREAKDOWN[k] if col in row)
            if k == "생활용품" and "다이소_1km" in row:
                detail_txt += f" (반경 1km: 다이소 {int(row['다이소_1km'])} · 올리브영 {int(row['올리브영_1km'])})"
        rows.append({"대분류": dname, "항목": label, "이 동네": here, "내역": detail_txt,
                     "부산 평균": avg, "점수": round(sc, 1), "평가": note, "비중": item_w.get(k, 1)})

detail = pd.DataFrame(rows)
st.dataframe(
    detail, hide_index=True, width="stretch", height=36 * (len(detail) + 1),
    column_config={
        "점수": st.column_config.ProgressColumn("점수", min_value=0, max_value=100, format="%.0f점",
                                              help="0~100점. 편의시설은 부산 상위 30% 수준이면 100점(충분하면 만점)."),
        "내역": st.column_config.TextColumn("내역", help="합쳐서 계산한 항목의 시설별 개수"),
        "비중": st.column_config.NumberColumn("분류 안 비중", help="같은 대분류 안에서 이 항목을 얼마나 볼지 (0~5)"),
    },
)
st.caption("평가 기준: 🟢 아주 좋음(80점↑) · 🟢 좋음(60–79) · 🟡 보통(40–59) · 🟠 부족(20–39) · 🔴 매우 부족(20 미만). "
           "시설 항목은 부산 상위 30% 수준이면 100점(충분하면 만점). "
           "'부산 평균'은 206개 동의 평균(시설은 면적 1km²당 개수)이에요. "
           "시설이 몰린 원도심 때문에 평균이 높은 편이라, '평균 수준'이면 꽤 많은 편이에요. 도보 시간은 직선거리 기준 어림값이에요. "
           "※ 다이소는 상가 데이터에 일부 매장만 등록되어 있어요.")

# 상세보기 선택 상자로 동네를 바꾸면 지도도 그 동네로 이동 (지도·표에서 고른 경우는 이미 반영됨)
if pick != st.session_state.get("shown_pick"):
    from_box = st.session_state.get("src") not in ("table", "map") and st.session_state.get("shown_pick") is not None
    st.session_state.shown_pick = pick
    st.session_state.src = None
    if from_box:
        st.session_state.focus = True
        st.session_state.tv += 1          # TOP 표의 이전 체크 표시를 지움
        st.session_state.last_table_row = None
        st.rerun()
else:
    st.session_state.src = None

# ---------------- 동네 비교하기 ----------------
st.markdown("#### ⚖️ 동네 비교하기")
cmp_default = [n for n in [pick] + top["name"].tolist() if n in options]
cmp_default = list(dict.fromkeys(cmp_default))[:2]
cmp = st.multiselect("비교할 동네를 2~3곳 고르세요", options, default=cmp_default, max_selections=3,
                     key=f"cmp_{sig}")
if len(cmp) >= 2:
    cr = allv.set_index("name").loc[cmp]
    table = {
        "종합점수": cr["종합점수"],
        "추천 순위": cr["순위"].apply(lambda x: f"{int(x)}위" if pd.notna(x) else "조건 밖"),
        **{f"{d} 점수": cr[f"{DIM_KEY[d]}_대분류"] for d in DIMS},
        "지하철역까지": cr["지하철역거리_km"].map(lambda x: f"{x}km ({walk(x)})"),
        "버스정류장": cr["버스정류장"].astype(int).astype(str) + "개",
        "편의점": cr["편의점"].astype(int).astype(str) + "개",
        "마트·슈퍼": cr["마트슈퍼"].astype(int).astype(str) + "개",
        "병원·약국": cr["병원약국"].astype(int).astype(str) + "개",
        "세탁소·빨래방": cr["세탁"].astype(int).astype(str) + "개",
        "다이소/올리브영 (반경 1km)": cr["다이소_1km"].astype(int).astype(str) + " / " + cr["올리브영_1km"].astype(int).astype(str),
        "식당 / 카페": cr["식당"].astype(int).astype(str) + " / " + cr["카페"].astype(int).astype(str),
        "술집": cr["술집"].astype(int).astype(str) + "개",
        "CCTV / 비상벨": cr["CCTV"].astype(int).astype(str) + " / " + cr["안전비상벨"].astype(int).astype(str),
        "원룸 시세 (월세 보증금/월세 · 전세)": cr.apply(price_txt, axis=1),
        "지구대·파출소 / 119": cr["경찰거리_km"].map(lambda x: f"{x}km") + " / " + cr["소방거리_km"].map(lambda x: f"{x}km"),
        "모텔(500m) / 장례식장(1km)": cr["모텔_500m"].astype(int).astype(str) + " / " + cr["장례식장_1km"].astype(int).astype(str),
        "학교 (1km)": cr["학교_1km"].astype(int).astype(str) + "곳",
        "평균 경사 / 고도": cr["경사도_도"].map(lambda x: f"{x}°") + " / " + cr["고도_m"].astype(int).astype(str) + "m",
        "유흥가 감점": cr["감점"].map(lambda x: f"−{x}" if x > 0 else "없음"),
    }
    num_df = pd.DataFrame(table).T                     # 숫자 그대로 (강조 계산용)
    num_df.columns = cmp
    cmp_df = num_df.apply(lambda col: col.map(lambda x: f"{x:.1f}" if isinstance(x, float) else str(x)))
    num_rows = ["종합점수"] + [f"{d} 점수" for d in DIMS]

    def best_style(r):
        # 점수 행에서 가장 높은 동네를 초록색으로 강조
        if r.name not in num_rows:
            return [""] * len(r)
        vals = pd.to_numeric(num_df.loc[r.name], errors="coerce")
        return ["background-color: rgba(76,175,80,0.35); font-weight: bold" if v == vals.max() else "" for v in vals]

    cc1, cc2 = st.columns([3, 2])
    cc1.dataframe(cmp_df.style.apply(best_style, axis=1), width="stretch", height=36 * (len(cmp_df) + 1))
    bar = pd.DataFrame({n: [float(cr.loc[n, f"{DIM_KEY[d]}_대분류"]) for d in DIMS] for n in cmp},
                       index=[DIM_KEY[d] for d in DIMS])
    try:   # 가로 막대: 항목 이름(교통·생활인프라…)을 가로로 읽을 수 있게
        cc2.bar_chart(bar, stack=False, horizontal=True, height=320, x_label="", y_label="")
    except TypeError:   # 옛 Streamlit 버전
        cc2.bar_chart(bar, height=320)
    cc2.caption("초록색 칸 = 그 점수가 가장 높은 동네")
else:
    st.caption("동네를 2곳 이상 고르면 나란히 비교해 줘요.")

with st.expander("ℹ️ 점수는 어떻게 계산되나요? / 한계"):
    st.markdown(f"""
**1단계 – 항목 점수 (0~100)**
- 밀도 항목: 시설 개수 ÷ 동 면적 → 로그 변환 → 부산 206개 동 중 **백분위**. 0개면 0점.
- 성격이 비슷한 시설은 **합쳐서 하나로** 계산: 병원·약국 / 세탁소·빨래방 / 생활용품점·다이소·올리브영 / 한식·분식·패스트푸드(식당)
- **충분하면 만점**: 편의시설·버스·CCTV 등은 백분위 {SAT_LEVEL} 이상(부산 상위 30%)이면 100점.
- 지하철역: 가장 가까운 역 0km = 100점 ~ 2km = 0점 / 조용함: 술집 밀도 백분위를 뒤집은 값 (술집 0개 = 100점)
- 집값: 원룸 월세 + 보증금×5%÷12 (월 부담) → 쌀수록 높은 백분위 / 경찰·소방: 지구대·파출소 0km=100~1.5km=0, 119안전센터 0km=100~2km=0 평균
- 기피시설: 반경 500m 모텔·여관 + 1km 장례식장×3 → 적을수록 높음 (0곳 = 100점) / 학교: 반경 1km 초중고 6곳 이상 만점
- 평지: 고도 데이터(SRTM 30m, AWS Terrain Tiles)로 경사를 구하고, 산이 섞이지 않게 **버스정류장·CCTV 위치(사람이 다니는 길)**에서만 평균 → 평평할수록 높은 백분위

**2단계 – 대분류 점수**: 같은 분류 안 항목들의 (비중) 가중평균.

**3단계 – 종합점수** = Σ(대분류 점수 × 중요도) / Σ중요도 − **유흥가 감점**
- 유흥가 감점: 조용함이 {QUIET_LIMIT}점 미만이면 ({QUIET_LIMIT} − 조용함) × {QUIET_PENALTY} 점 감점 (최대 15점). 조용함 중요도를 0으로 두면 감점 없음.

**기본 중요도(대중 선호) 근거**: 한국갤럽 '2024 부동산 트렌드 보고서'의 이사 결정 고려 요인 —
교통 편리성 52% > 직주근접 47% > 생활편의 40% > 주거·자연환경 쾌적성 23%.
여기에 '조용함'을 따로 떼어 중요도 4로, 1인가구 안전 불안을 반영해 '안전' 3으로 두었어요.

**한계**: CCTV가 많다고 꼭 안전한 건 아님. 상가 데이터는 분기마다 갱신, 다이소는 일부 매장만 등록.
시세는 연립·다세대·오피스텔 원룸 실거래 중앙값(법정동→행정동 배정, 거래 10건 미만이면 구 값)이라 실제 매물 호가와 다를 수 있어요.
통근시간은 지하철+도보 추정(버스·동해선 미반영). 거리는 직선거리. 경사도는 30m 해상도라 짧은 계단·골목 경사는 반영이 덜 돼요. 기본 중요도는 아파트 거주자 대상 조사라 자취생과 다를 수 있어요.
""")
