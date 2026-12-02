"""
추가 데이터 → data/dong_scores.geojson 에 열 추가 (prepare_data.py 실행 뒤에 실행)
실행:  python prepare_extra.py      (geopandas, pillow 필요: requirements-data.txt)

1) 경사도(언덕) : AWS Terrain Tiles(Terrarium, SRTM 30m 기반 고도) → 동네 '생활권' 평균 경사
   - 동 전체 평균을 쓰면 산(금정산·황령산 등)이 섞여서 왜곡됨
   - 그래서 사람이 다니는 길 위의 점(버스정류장 + CCTV 위치)에서만 경사를 재서 평균
   - 결과: 경사도_도(평균 경사, 도), 고도_m(평균 고도), 평지_점수(평평할수록 높음, 백분위)
"""
import glob
import math
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import geopandas as gpd
import numpy as np
import pandas as pd
from PIL import Image


# prepare_data.py와 같은 도우미 함수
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



BASE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(BASE, "raw")
OUT = os.path.join(BASE, "data", "dong_scores.geojson")
DEM_DIR = os.path.join(RAW, "dem_tiles")
Z = 13                                    # 줌 13 ≈ 픽셀 16m (부산 위도)
BBOX = (128.75, 34.88, 129.32, 35.40)     # 부산 경도·위도 범위


def tile_xy(lon, lat):
    n = 2 ** Z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def load_dem():
    """고도 타일을 받아(없을 때만) 하나의 고도 배열로 붙임."""
    os.makedirs(DEM_DIR, exist_ok=True)
    x0, y1 = tile_xy(BBOX[0], BBOX[1])
    x1, y0 = tile_xy(BBOX[2], BBOX[3])
    xs, ys = range(x0, x1 + 1), range(y0, y1 + 1)

    def get(xy):
        f = os.path.join(DEM_DIR, f"{Z}_{xy[0]}_{xy[1]}.png")
        if not os.path.exists(f):
            urllib.request.urlretrieve(
                f"https://elevation-tiles-prod.s3.amazonaws.com/terrarium/{Z}/{xy[0]}/{xy[1]}.png", f)
        return f

    with ThreadPoolExecutor(16) as ex:
        list(ex.map(get, [(x, y) for x in xs for y in ys]))
    rows = []
    for y in ys:
        row = []
        for x in xs:
            a = np.asarray(Image.open(os.path.join(DEM_DIR, f"{Z}_{x}_{y}.png")).convert("RGB")).astype(float)
            row.append(a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768)   # Terrarium 인코딩
        rows.append(np.hstack(row))
    return np.vstack(rows), x0, y0


def main():
    dem, x0, y0 = load_dem()
    n = 2 ** Z
    lat_c = 35.15
    px_m = 40075016.686 * math.cos(math.radians(lat_c)) / (n * 256)   # 픽셀 한 칸의 실제 길이(m)
    # 경사: 양옆 2칸(약 30m 간격) 고도 차이로 계산 → 도(°)
    k = 2
    pad = np.pad(dem, k, mode="edge")
    dzdx = (pad[k:-k, 2 * k:] - pad[k:-k, :-2 * k]) / (2 * k * px_m)
    dzdy = (pad[2 * k:, k:-k] - pad[:-2 * k, k:-k]) / (2 * k * px_m)
    slope = np.degrees(np.arctan(np.hypot(dzdx, dzdy)))

    def sample(arr, lon, lat):
        px = ((lon + 180) / 360 * n - x0) * 256
        py = ((1 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2 * n - y0) * 256
        ix = np.clip(px.astype(int), 0, arr.shape[1] - 1)
        iy = np.clip(py.astype(int), 0, arr.shape[0] - 1)
        return arr[iy, ix]

    gdf = gpd.read_file(OUT)
    # 생활권 점: 버스정류장 + CCTV
    pts = [gpd.read_file(glob.glob(os.path.join(RAW, "**", "tl_bus_station_info.shp"), recursive=True)[0]).to_crs(4326)[["geometry"]]]
    f = glob.glob(os.path.join(RAW, "**", "CCTV*.csv"), recursive=True)
    if f:
        c = read_csv_any(f[0])
        pts.append(to_points(c, find_col(c, "경도"), find_col(c, "위도"))[["geometry"]])
    pts = gpd.GeoDataFrame(pd.concat(pts, ignore_index=True), crs=4326)
    pts["slope"] = sample(slope, pts.geometry.x.values, pts.geometry.y.values)
    pts["elev"] = sample(dem, pts.geometry.x.values, pts.geometry.y.values)
    j = gpd.sjoin(pts, gdf[["emdcd", "geometry"]], predicate="within", how="inner")
    agg = j.groupby("emdcd").agg(경사도_도=("slope", "mean"), 고도_m=("elev", "median"), 경사_표본=("slope", "size"))
    gdf = gdf.drop(columns=[c for c in ["경사도_도", "고도_m", "경사_표본", "평지_점수"] if c in gdf.columns])
    gdf = gdf.merge(agg, left_on="emdcd", right_index=True, how="left")
    # 생활권 점이 너무 적은 동(10개 미만)은 동 전체 픽셀 평균으로 대체
    few = gdf["경사_표본"].fillna(0) < 10
    for i in gdf.index[few]:
        b = gdf.loc[i, "geometry"].bounds
        lon = np.linspace(b[0], b[2], 40)
        lat = np.linspace(b[1], b[3], 40)
        LO, LA = np.meshgrid(lon, lat)
        inside = gpd.GeoSeries(gpd.points_from_xy(LO.ravel(), LA.ravel()), crs=4326).within(gdf.loc[i, "geometry"]).values
        gdf.loc[i, "경사도_도"] = sample(slope, LO.ravel()[inside], LA.ravel()[inside]).mean()
        gdf.loc[i, "고도_m"] = np.median(sample(dem, LO.ravel()[inside], LA.ravel()[inside]))
    gdf["경사도_도"] = gdf["경사도_도"].round(1)
    gdf["고도_m"] = gdf["고도_m"].round(0)
    gdf["평지_점수"] = (100 - gdf["경사도_도"].rank(pct=True) * 100).round(1)   # 평평할수록 높음
    gdf["경사_표본"] = gdf["경사_표본"].fillna(0).astype(int)
    gdf.to_file(OUT, driver="GeoJSON")
    print(gdf[["name", "경사도_도", "고도_m", "평지_점수", "경사_표본"]].sort_values("경사도_도").to_string())




# ---------------------------------------------------------------------------
# 2) 주변시설: 경찰(지구대·파출소) · 소방(소방서·119안전센터) · 학교 · 기피시설(모텔·여관·장례식장)
#    raw/facility/ 의 CSV 사용 (README.txt에 출처)
# 3) 시세: 국토부 실거래가 원룸(전용 33㎡ 이하) 전월세 중앙값 → 행정동에 배정
# ---------------------------------------------------------------------------
import re  # noqa: E402

FAC = os.path.join(RAW, "facility")


def hav(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * np.arcsin(np.sqrt(a))


def nearest_m(gdf, pts):
    return np.array([hav(r.mk_lat, r.mk_lon, pts["위도"].values, pts["경도"].values).min() for r in gdf.itertuples()])


def count_within(gdf, pts, m):
    return np.array([(hav(r.mk_lat, r.mk_lon, pts["위도"].values, pts["경도"].values) <= m).sum() for r in gdf.itertuples()])


def facilities(gdf):
    police = pd.read_csv(os.path.join(FAC, "police_busan.csv"))
    fire = pd.read_csv(os.path.join(FAC, "fire_busan.csv")).drop_duplicates(["위도", "경도"])
    school = pd.read_csv(os.path.join(FAC, "school_busan.csv"))
    avoid = pd.read_csv(os.path.join(FAC, "avoid_busan.csv"))
    gdf["경찰거리_km"] = (nearest_m(gdf, police) / 1000).round(2)
    gdf["소방거리_km"] = (nearest_m(gdf, fire) / 1000).round(2)
    # 공공시설 점수: 경찰 0km=100 ~ 1.5km=0, 소방 0km=100 ~ 2km=0 의 평균
    gdf["공공시설_점수"] = ((100 * (1 - gdf["경찰거리_km"] / 1.5)).clip(0, 100) * 0.5
                       + (100 * (1 - gdf["소방거리_km"] / 2)).clip(0, 100) * 0.5).round(1)
    gdf["학교_1km"] = count_within(gdf, school, 1000)
    gdf["학교_점수"] = (gdf["학교_1km"].clip(upper=6) / 6 * 100).round(1)        # 6곳 이상이면 만점
    gdf["모텔_500m"] = count_within(gdf, avoid[avoid["유형"] == "여관/모텔"], 500)
    gdf["장례식장_1km"] = count_within(gdf, avoid[avoid["유형"] == "장례식장"], 1000)
    bad = gdf["모텔_500m"] + gdf["장례식장_1km"] * 3                              # 장례식장은 가중 3
    gdf["기피시설_점수"] = (100 - bad.rank(pct=True) * 100).where(bad > 0, 100).round(1)
    return gdf


def root(name):
    """동 이름의 뿌리: 대연1동→대연, 토성동2가→토성, 기장읍 청강리→기장읍, 반여2·3동→반여"""
    name = name.split(" ")[0] if name.endswith("리") else name
    if name.endswith(("읍", "면")):
        return name
    return re.sub(r"(제?\d+(·\d+)*동|동\d+가|동)$", "", name)


def rent(gdf):
    r = pd.read_csv(os.path.join(RAW, "rent_busan.csv"), comment="#").dropna(subset=["법정동"])
    cut = r.index[r["법정동"].astype(str).str.startswith("#")]
    r = r[~r["법정동"].astype(str).str.startswith("#")]
    gu = r[r["법정동"].str.count(" ") == 0]                       # 아래쪽 구 평균 줄
    dong = r[r["법정동"].str.count(" ") >= 1].copy()
    dong["gu"] = dong["법정동"].str.split(" ").str[0]
    dong["root"] = dong["법정동"].str.split(" ", n=1).str[1].map(root)
    gu = gu.set_index("법정동")
    rows = []
    for g in gdf.itertuples():
        m = dong[(dong["gu"] == g.sggnm) & (dong["root"] == root(g.emdnm))]
        n_w, n_j = m["월세건수"].sum(), m["전세건수"].sum()

        def wavg(col, n):
            ok = m[n] > 0
            return (m.loc[ok, col] * m.loc[ok, n]).sum() / m.loc[ok, n].sum() if ok.any() else np.nan
        if n_w >= 10:
            dep, mon, src = wavg("월세보증금중앙", "월세건수"), wavg("월세중앙", "월세건수"), "동"
        else:
            dep, mon, src = gu.loc[g.sggnm, "월세보증금중앙"], gu.loc[g.sggnm, "월세중앙"], "구"
        jeon = wavg("전세중앙", "전세건수") if n_j >= 5 else gu.loc[g.sggnm, "전세중앙"]
        rows.append((round(dep / 50) * 50, round(mon), round(jeon / 100) * 100, int(n_w), src))
    gdf[["월세보증금", "월세", "전세", "월세거래수", "시세기준"]] = pd.DataFrame(rows, index=gdf.index)
    # 월 부담 = 월세 + 보증금 기회비용(연 5%) → 쌀수록 높은 점수
    burden = gdf["월세"] + gdf["월세보증금"] * 0.05 / 12
    gdf["월부담_만원"] = burden.round(1)
    gdf["집값_점수"] = (100 - burden.rank(pct=True) * 100 + 100 / len(gdf)).clip(0, 100).round(1)
    return gdf


def extra():
    gdf = gpd.read_file(OUT)
    gdf = facilities(gdf)
    gdf = rent(gdf)
    gdf.to_file(OUT, driver="GeoJSON")
    print(gdf[["name", "공공시설_점수", "학교_1km", "모텔_500m", "장례식장_1km", "기피시설_점수",
               "월세보증금", "월세", "전세", "시세기준", "집값_점수"]].head(40).to_string())
    print(gdf["시세기준"].value_counts())


if __name__ == "__main__":
    main()     # 경사도
    extra()    # 주변시설 · 시세
