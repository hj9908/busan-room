"""
1단계: 원본 공공데이터 -> 행정동별 점수표 만들기 (데이터 정제·병합)

입력 (raw 폴더):
  - busan_emd.geojson                       : 부산 행정동 경계 (admdongkor)
  - bus/tl_bus_station_info.shp             : 부산광역시_버스 정류소 정보(SHP)
  - CCTV정보_부산광역시.csv                  : 행정안전부 CCTV정보
  - 안전비상벨위치정보_부산광역시.csv         : 행정안전부 안전비상벨위치정보
  - 지하철역_부산.csv                        : 부산교통공사_도시철도역사정보
  - 상가정보_부산_*.csv (이름에 '부산','상가') : 소상공인시장진흥공단_상가(상권)정보

출력:
  - data/dong_scores.geojson : 행정동별 시설 개수, 0~100점 점수, 지하철역 거리 등
"""
import glob
import os
import sys

import geopandas as gpd
import numpy as np
import pandas as pd

RAW = sys.argv[1] if len(sys.argv) > 1 else "raw"
OUT = "data"
os.makedirs(OUT, exist_ok=True)

# 상가정보에서 뽑을 항목
#   ("대", 값)       = 상권업종대분류명 일치
#   ("중", [값들])   = 상권업종중분류명 일치
#   ("소", [값들])   = 상권업종소분류명 일치
#   ("상호", 정규식) = 상호명에 포함 (브랜드 매장)
SHOP_GROUPS = {
    # 생활편의
    "편의점": ("소", ["편의점"]),
    "마트슈퍼": ("소", ["슈퍼마켓"]),
    "다이소": ("상호", "다이소"),
    "올리브영": ("상호", "올리브영"),
    "세탁소": ("소", ["세탁소"]),
    "코인세탁": ("소", ["셀프 빨래방"]),
    "생활용품점": ("중", ["기타 생활용품 소매"]),
    # 음식
    "한식": ("중", ["한식"]),
    "분식": ("소", ["김밥/만두/분식"]),
    "패스트푸드": ("소", ["치킨", "피자", "버거"]),
    "카페": ("소", ["카페"]),
    # 건강
    "병원": ("대", "보건의료"),
    "약국": ("소", ["약국"]),
    "헬스장": ("소", ["헬스장"]),
    # 공부
    "독서실": ("소", ["독서실/스터디 카페"]),
    # 조용함 계산용 (화면에는 직접 안 나옴)
    "음식점전체": ("대", "음식"),
    "술집": ("소", ["요리 주점", "일반 유흥 주점", "생맥주 전문", "무도 유흥 주점"]),
}


def read_csv_any(path, **kw):
    for enc in ("utf-8-sig", "cp949", "utf-16"):
        try:
            if enc == "utf-16":   # 탭 구분 UTF-16 파일(부산교통공사 역사정보)도 읽을 수 있게
                return pd.read_csv(path, encoding=enc, sep=None, engine="python", **kw)
            return pd.read_csv(path, encoding=enc, low_memory=False, **kw)
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise RuntimeError(f"인코딩을 알 수 없음: {path}")


def find_col(df, *cands):
    for k in cands:
        for c in df.columns:
            if k in str(c):
                return c
    raise KeyError(f"{cands} 열을 찾지 못함. 열 목록: {list(df.columns)}")


def to_points(df, lon_col, lat_col):
    df = df.copy()
    df[lon_col] = pd.to_numeric(df[lon_col], errors="coerce")
    df[lat_col] = pd.to_numeric(df[lat_col], errors="coerce")
    # 결측치·이상치 제거 (부산 대략 범위 밖 좌표 제거)
    df = df[df[lon_col].between(128.7, 129.4) & df[lat_col].between(34.9, 35.45)]
    return gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df[lon_col], df[lat_col]), crs=4326)


def count_in_dong(dong, pts, name, weight_col=None):
    cols = ["geometry"] + ([weight_col] if weight_col else [])
    j = gpd.sjoin(pts[cols], dong[["emdcd", "geometry"]], predicate="within", how="inner")
    s = j.groupby("emdcd")[weight_col].sum() if weight_col else j.groupby("emdcd").size()
    return s.rename(name)


def first(pattern):
    fs = glob.glob(os.path.join(RAW, "**", pattern), recursive=True)
    return fs[0] if fs else None


# ---------- 1) 행정동 경계 ----------
dong = gpd.read_file(os.path.join(RAW, "busan_emd.geojson")).to_crs(4326)
dong["area_km2"] = dong.to_crs(5179).area / 1e6
print("행정동:", len(dong))
counts = []
brand_pts = {}   # 다이소·올리브영 매장 위치 (반경 개수 계산용)
RADIUS_KM = 1.0

# ---------- 2) 버스정류소 ----------
bus = gpd.read_file(first("tl_bus_station_info.shp")).to_crs(4326)
counts.append(count_in_dong(dong, bus, "버스정류장"))
print("버스정류장:", len(bus))

# ---------- 3) CCTV (밤길 안전과 관련 있는 목적만) ----------
f = first("CCTV*.csv")
if f:
    cctv = read_csv_any(f)
    cctv = cctv[cctv[find_col(cctv, "도로명주소", "지번주소")].astype(str).str.contains("부산")]
    purpose = find_col(cctv, "설치목적")
    cctv = cctv[cctv[purpose].isin(["생활방범", "다목적", "어린이보호", "차량방범"])]
    cam = find_col(cctv, "카메라대수")
    cctv[cam] = pd.to_numeric(cctv[cam], errors="coerce").fillna(1)
    p = to_points(cctv, find_col(cctv, "경도"), find_col(cctv, "위도"))
    counts.append(count_in_dong(dong, p, "CCTV", weight_col=cam))
    print("CCTV(부산, 안전 목적):", len(p))

# ---------- 4) 안전비상벨 ----------
f = first("안전비상벨*.csv")
if f:
    bell = read_csv_any(f)
    p = to_points(bell, find_col(bell, "경도"), find_col(bell, "위도"))
    counts.append(count_in_dong(dong, p, "안전비상벨"))
    print("안전비상벨:", len(p))

# ---------- 5) 상가정보 ----------
f = first("*부산*상가*.csv") or first("*상가*부산*.csv")
if f:
    shop = read_csv_any(f)
    p = to_points(shop, find_col(shop, "경도"), find_col(shop, "위도"))
    big, mid, small = find_col(p, "대분류명"), find_col(p, "중분류명"), find_col(p, "소분류명")
    name = find_col(p, "상호명")
    for g, (lvl, val) in SHOP_GROUPS.items():
        if lvl == "대":
            sub = p[p[big] == val]
        elif lvl == "중":
            sub = p[p[mid].isin(val)]
        elif lvl == "소":
            sub = p[p[small].isin(val)]
        else:
            sub = p[p[name].astype(str).str.contains(val)]
        counts.append(count_in_dong(dong, sub, g))
        if lvl == "상호":
            brand_pts[g] = sub
        print(f"{g}:", len(sub))
else:
    print("!! 상가정보 부산 파일 없음 - 건너뜀")

# ---------- 6) 병합 ----------
df = dong.set_index("emdcd").join(pd.concat(counts, axis=1)).fillna(0)
cnt_cols = [c.name for c in counts]
df[cnt_cols] = df[cnt_cols].astype(int)

# 대표점(마커 위치)·경계 범위 (앱이 geopandas 없이 지도를 그릴 수 있도록 미리 계산)
rp = df.geometry.representative_point()
df["mk_lat"], df["mk_lon"] = rp.y.round(6), rp.x.round(6)
b = df.geometry.bounds
df["minx"], df["miny"], df["maxx"], df["maxy"] = b.minx, b.miny, b.maxx, b.maxy

# ---------- 6-1) 성격이 비슷한 항목 합치기 (앱에서는 합친 항목만 점수로 사용) ----------
COMBINE = {
    "병원약국": ["병원", "약국"],
    "세탁": ["세탁소", "코인세탁"],
    "생활용품": ["생활용품점", "다이소", "올리브영"],
    "식당": ["한식", "분식", "패스트푸드"],
}
for new, parts in COMBINE.items():
    have = [c for c in parts if c in df.columns]
    if have:
        df[new] = df[have].sum(axis=1).astype(int)
        cnt_cols.append(new)

# ---------- 7) 지하철역까지 거리 ----------
f = first("지하철역*.csv")
if f:
    st = read_csv_any(f)
    sp = to_points(st, find_col(st, "경도"), find_col(st, "위도")).to_crs(5179)
    rp_m = gpd.GeoSeries(rp, crs=4326).to_crs(5179)
    df["지하철역거리_km"] = [round(sp.distance(pt).min() / 1000, 2) for pt in rp_m]
    # 0km=100점, 2km 이상=0점 (걸어서 갈 만한 거리 기준)
    df["지하철역_점수"] = (100 * (1 - df["지하철역거리_km"] / 2)).clip(0, 100).round(1)
    print("지하철역:", len(sp))

# ---------- 8) 다이소·올리브영: 동 안 개수 대신 '반경 1km 안 매장 수' ----------
# 매장 수가 적어서 동 경계 안만 세면 대부분 0이 됨 → 동네 중심에서 반경 1km로 셈
rp_m = gpd.GeoSeries(rp, crs=4326).to_crs(5179)
for g, pts in brand_pts.items():
    pm = pts.to_crs(5179)
    df[f"{g}_1km"] = [int((pm.distance(pt) <= RADIUS_KM * 1000).sum()) for pt in rp_m]
    df[f"{g}_점수"] = (df[f"{g}_1km"].clip(upper=3) / 3 * 100).round(1)   # 3개 이상이면 만점

# ---------- 9) 점수화 (나머지 항목: 면적당 밀도 백분위) ----------
SKIP = {"음식점전체", "술집"} | set(brand_pts)
for c in cnt_cols:
    if c in SKIP:
        continue
    dens = df[c] / df["area_km2"].clip(lower=0.05)          # km²당 밀도
    # 밀도는 한쪽으로 쏠림(오른쪽 꼬리) -> log 변환 후 백분위 순위로 0~100점
    # 시설이 0개인 동은 0점 (동점 처리 때문에 0개인데 중간 점수가 나오는 것 방지)
    sc = np.log1p(dens).rank(pct=True) * 100
    df[f"{c}_점수"] = sc.where(df[c] > 0, 0).round(1)

# 조용함 = 술집 밀도가 낮을수록 높음 (술집이 없으면 100점)
#  ※ v1에서는 '술집×0.6 + 음식점×0.4'로 계산해서 '식당 많음'과 충돌했음 → 술집만 쓰도록 수정 (README 참고)
def pct(c):
    return np.log1p(df[c] / df["area_km2"].clip(lower=0.05)).rank(pct=True) * 100
df["조용함_점수"] = (100 - pct("술집")).where(df["술집"] > 0, 100).round(1)
df["조용함_v1_점수"] = (100 - (pct("술집") * 0.6 + pct("음식점전체") * 0.4)).round(1)   # 비교 기록용

df = df.reset_index()
df["name"] = df["sggnm"] + " " + df["emdnm"]
df = df.drop(columns=[c for c in ["emd7", "emd8", "sidocd", "sidonm"] if c in df.columns])
df.to_file(os.path.join(OUT, "dong_scores.geojson"), driver="GeoJSON")
print("저장:", os.path.join(OUT, "dong_scores.geojson"))
print(df[["name"] + [c for c in df.columns if c.endswith("_점수")]].head(3).to_string())
