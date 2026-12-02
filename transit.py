"""
지역·랜드마크 목록 + 지하철 기준 통근시간 추정 (txt 1·2번)

통근시간 = 출발 동네 → 가까운 역 도보 + 대기 3분 + 지하철 (역 1구간 2분, 환승 5분) + 도착역 → 목적지 도보
  - 도보: 직선거리 ÷ 분당 67m (앱의 다른 도보 시간과 같은 기준)
  - 목적지까지 그냥 걷는 게 더 빠르면 도보 시간 사용
  - 한계: 버스·동해선(코레일)은 반영 안 함 → '추정치'
"""
import heapq
import os

import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
WALK = 67            # m/분
WAIT, HOP, TRANSFER = 3, 2, 5
NEAR_K = 3           # 출발·도착 동네에서 고려할 가까운 역 수

# 주요 대학·명소 (지하철역 이름에 없는 곳만, 위도·경도)
LANDMARKS = {
    "동아대 승학캠퍼스": (35.1163, 128.9680), "동아대 부민캠퍼스": (35.1036, 129.0176),
    "부산대": (35.2332, 129.0790), "부경대 대연캠퍼스": (35.1336, 129.1030), "경성대": (35.1376, 129.0998),
    "동의대": (35.1435, 129.0340), "신라대": (35.1683, 128.9970), "부산외대": (35.2654, 129.0890),
    "한국해양대": (35.0760, 129.0870), "동명대": (35.1220, 129.1050),
    "해운대해수욕장": (35.1587, 129.1604), "광안리해수욕장": (35.1532, 129.1187),
}


def _hav(lat1, lon1, lat2, lon2):
    """직선거리(m)."""
    r = 6371000
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(a))


def load_stations():
    st = pd.read_csv(os.path.join(BASE, "raw", "지하철역_부산.csv"), encoding="utf-16", sep=None, engine="python")
    st = st.rename(columns={"역번호": "no", "역사명": "name", "노선명": "line", "역위도": "lat", "역경도": "lon"})
    st["name"] = (st["name"].astype(str).str.strip().str.replace(r"\(.*\)", "", regex=True)
                  .str.strip().str.replace(r"역$", "", regex=True))
    return st[["no", "name", "line", "lat", "lon"]].reset_index(drop=True)


def build_graph(st):
    """노선 안에서 역번호 순서대로 이웃, 이름이 같은 역(환승역)은 환승으로 연결."""
    g = {i: [] for i in st.index}
    for _, grp in st.sort_values("no").groupby("line"):
        idx = list(grp.index)
        for a, b in zip(idx, idx[1:]):
            g[a].append((b, HOP))
            g[b].append((a, HOP))
    for _, grp in st.groupby("name"):
        idx = list(grp.index)
        for a in idx:
            for b in idx:
                if a != b:
                    g[a].append((b, TRANSFER))
    return g


def places(df_dong, st):
    """AI·화면에서 고를 수 있는 장소 목록: 이름 → (위도, 경도, 종류)."""
    p = {}
    for gu in sorted(df_dong["sggnm"].unique()):
        p[gu] = (None, None, "구")
    for _, r in df_dong.iterrows():
        p[r["emdnm"]] = (r["mk_lat"], r["mk_lon"], "동")
    for _, r in st.drop_duplicates("name").iterrows():
        p[r["name"] + "역"] = (r["lat"], r["lon"], "역")
    for k, (la, lo) in LANDMARKS.items():
        p[k] = (la, lo, "명소")
    return p


def commute_minutes(df_dong, st, graph, lat, lon):
    """각 동네(대표점)에서 목적지(lat, lon)까지 추정 시간(분)."""
    d_dest = _hav(st["lat"].values, st["lon"].values, lat, lon)
    # 목적지에서 거꾸로: 도착역 후보 → 모든 역까지 최단 시간
    dist = {i: np.inf for i in st.index}
    pq = []
    for i in np.argsort(d_dest)[:NEAR_K]:
        dist[i] = d_dest[i] / WALK
        heapq.heappush(pq, (dist[i], i))
    while pq:
        d, u = heapq.heappop(pq)
        if d > dist[u]:
            continue
        for v, w in graph[u]:
            if d + w < dist[v]:
                dist[v] = d + w
                heapq.heappush(pq, (dist[v], v))
    sd = np.array([dist[i] for i in st.index])
    out = []
    for _, r in df_dong.iterrows():
        d0 = _hav(st["lat"].values, st["lon"].values, r["mk_lat"], r["mk_lon"])
        near = np.argsort(d0)[:NEAR_K]
        by_sub = min(d0[i] / WALK + WAIT + sd[i] for i in near)
        direct = _hav(r["mk_lat"], r["mk_lon"], lat, lon) / WALK
        out.append(round(float(min(by_sub, direct))))
    return pd.Series(out, index=df_dong.index)


def within_km(df_dong, lat, lon, km):
    return _hav(df_dong["mk_lat"].values, df_dong["mk_lon"].values, lat, lon) <= km * 1000
