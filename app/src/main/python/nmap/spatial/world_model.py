import math
import re
import gc
from typing import List, Dict, Any, Optional, Tuple
import networkx as nx
import threading
from nmap.spatial.grid_index import GridSpatialIndex
from nmap.spatial.pure_geometry import find_closest_point_on_line, get_line_bounds, is_point_in_polygon
from nmap.spatial.geometry import (
    haversine_distance,
    calculate_bearing,
    relative_bearing,
    bearing_to_clock_position,
    bearing_to_cardinal,
    bearing_to_relative_direction
)
from nmap.spatial.real_poi_fetcher import RealPoiFetcher
from nmap.spatial.taiwan_signals import TaiwanSignalManager
from nmap.spatial.sidewalk_hazards import SidewalkHazardScanner
from nmap.spatial.mrt_accessibility import MrtAccessibilityDirectory
from nmap.spatial.hmm_matcher import HmmMapMatcher

METERS_PER_DEG_LAT = 111139.0
GRID_CELL_SIZE_DEG = 0.0004
AREA_GRID_CELL_SIZE_DEG = 0.002
OFFLINE_POI_QUERY_RADIUS_DEG = 0.005
POI_DEDUP_RADIUS_M = 18.0
POI_DEDUP_RADIUS_SQ = POI_DEDUP_RADIUS_M * POI_DEDUP_RADIUS_M
BUILDING_DEDUP_RADIUS_M = 3.0
BUILDING_DEDUP_RADIUS_SQ = BUILDING_DEDUP_RADIUS_M * BUILDING_DEDUP_RADIUS_M
ADDRESS_CONSENSUS_MAX_DIST_M = 40.0

GENERIC_BUILDING_TAGS = frozenset({
    "apartments", "apartment", "residential", "commercial", "yes", "building",
    "house", "hotel", "office", "retail", "roof", "terrace", "dormitory",
    "school", "public", "industrial", "garages", "shed", "service", "detached",
    "construction", "civic", "hospital", "kindergarten", "kiosk", "warehouse",
    "建築物", "無名大樓", "房屋"
})
_REL_DIR_SECTORS = (
    "正前方", "右前方", "右側", "右後方",
    "正後方", "左後方", "左側", "左前方"
)


"""
【台灣 50+ 熱門連鎖品牌大字典 (Taiwan Chain Brand Auto-Recognizer)】
為什麼要硬編碼 (Hardcode) 這個字典，而不使用 LLM？
1. 視障導航需要「絕對的即時性 (0-latency)」：在街上每走一步，系統可能需要掃描周圍幾十個 POI。
   如果呼叫語言模型進行實體識別 (NER)，延遲高達數秒，對於正在移動的視障者是致命的危險。
2. 資料清洗 (Data Sanitization)：OSM 或商工登記資料往往會帶有雜亂的字尾 (例如: "統一超商股份有限公司台北分公司")。
   透過 O(1) 的雜湊查找與子字串比對，可以瞬間將其轉換為視障者熟悉的 "7-Eleven 統一超商"。
"""
TAIWAN_BRAND_DICTIONARY = {
    "7-Eleven": "7-Eleven 統一超商", "7-11": "7-Eleven 統一超商", "統一超商": "7-Eleven 統一超商",
    "FamilyMart": "全家便利商店", "全家": "全家便利商店",
    "Hi-Life": "萊爾富便利商店", "萊爾富": "萊爾富便利商店",
    "OK Mart": "OK便利商店", "OK超商": "OK便利商店",
    "PX Mart": "全聯福利中心", "全聯": "全聯福利中心",
    "Carrefour": "家樂福", "美廉社": "美廉社", "愛買": "愛買", "大潤發": "大潤發", "Costco": "好市多",
    "50嵐": "50嵐手搖飲", "清心福全": "清心福全飲料店", "Louisa": "路易莎咖啡", "路易莎": "路易莎咖啡",
    "Starbucks": "星巴克咖啡", "星巴克": "星巴克咖啡", "Milksha": "迷客夏手搖飲", "迷客夏": "迷客夏手搖飲",
    "可不可": "可不可熟成紅茶", "麻古": "麻古茶坊", "大苑子": "大苑子水果茶", "CoCo": "CoCo都可飲料",
    "龜記": "龜記茗品", "得正": "得正烏龍茶", "五桐號": "五桐號手搖飲", "春水堂": "春水堂人文茶館",
    "麥當勞": "麥當勞速食店", "McDonald's": "麥當勞速食店", "肯德基": "肯德基炸雞", "KFC": "肯德基炸雞",
    "摩斯": "摩斯漢堡 MOS", "MOS Burger": "摩斯漢堡 MOS", "八方雲集": "八方雲集鍋貼水餃",
    "三商巧福": "三商巧福牛肉麵", "爭鮮": "爭鮮迴轉壽司", "壽司郎": "壽司郎 Sushiro", "藏壽司": "藏壽司 Kura",
    "薩莉亞": "薩莉亞義式餐飲", "鬍鬚張": "鬍鬚張魯肉飯", "鼎泰豐": "鼎泰豐小籠包", "孫東寶": "孫東寶台式牛排",
    "屈臣氏": "屈臣氏藥妝 Watsons", "Watsons": "屈臣氏藥妝 Watsons", "康是美": "康是美藥妝 Cosmed",
    "寶雅": "寶雅生活館 POYA", "POYA": "寶雅生活館 POYA", "小北百貨": "小北百貨", "大創": "大創 DAISO",
    "MUJI": "無印良品 MUJI", "無印良品": "無印良品 MUJI", "誠品": "誠品書店/生活館",
    "台灣銀行": "臺灣銀行", "中國信託": "中國信託商業銀行", "國泰世華": "國泰世華銀行", "玉山銀行": "玉山商業銀行",
    "台新銀行": "台新國際商業銀行", "中華郵政": "中華郵政 (郵局)", "郵局": "中華郵政 (郵局)",
    "信義房屋": "信義房屋房仲", "永慶房屋": "永慶房屋房仲", "中信房屋": "中信房屋房仲", "住商不動產": "住商不動產"
}


class SpatialPOI:
    """
    【空間興趣點 (Spatial Point of Interest)】
    將原始資料庫的 POI 進行封裝，並提供相對方位計算。
    """

    def __init__(self, raw_poi: Dict[str, Any]):
        self.id = raw_poi["id"]
        raw_name = raw_poi.get("name", "未命名設施")
        
        # Recognize famous Taiwan brands
        recognized_brand = ""
        for b_key, b_val in TAIWAN_BRAND_DICTIONARY.items():
            if b_key.lower() in raw_name.lower():
                recognized_brand = b_val
                break

        self.name = recognized_brand if recognized_brand else raw_name
        self.category = raw_poi.get("category", "amenity")
        self.lat = raw_poi["lat"]
        self.lon = raw_poi["lon"]
        self.phone = raw_poi.get("phone", "")
        self.website = raw_poi.get("website", "")
        self.opening_hours = raw_poi.get("opening_hours", "")
        self.wheelchair = raw_poi.get("wheelchair", "unknown")
        self.level = raw_poi.get("level", "")
        self.cuisine = raw_poi.get("cuisine", "")
        self.brand = raw_poi.get("brand", "") or recognized_brand
        self.payment = raw_poi.get("payment", "")
        self.takeaway = raw_poi.get("takeaway", "")
        self.tags = raw_poi.get("tags", {})
        
        # 門牌地址與樓層完整屬性封裝
        self.address = raw_poi.get("address", "") or self.tags.get("address", "") or self.tags.get("addr:full", "")
        self.street = raw_poi.get("street", "") or self.tags.get("addr:street", "")
        self.housenumber = raw_poi.get("housenumber", "") or self.tags.get("addr:housenumber", "")
        self.floor = raw_poi.get("floor", "") or self.tags.get("floor", "") or "1F"
        self.legal_name = raw_poi.get("legal_name", "") or self.tags.get("legal_name", "")
        self.business_desc = raw_poi.get("business_desc", "") or self.tags.get("business_desc", "")
        raw_display = self.name or self.legal_name or self.brand or self.category or ""
        self.clean_name = str(raw_display).strip()
        self.clean_name_lower = self.clean_name.lower()
        self.category_lower = (self.category or "").lower()
        self.is_generic = (not self.clean_name) or (self.clean_name_lower in GENERIC_BUILDING_TAGS)
        raw_floor_tag = raw_poi.get("floor") or self.tags.get("floor") or self.tags.get("level") or ""
        self.floor_upper = str(raw_floor_tag).strip().upper()

    def calculate_relative(self, ref_lat: float, ref_lon: float, heading_deg: float) -> Dict[str, Any]:
        """
        【計算相對方位與非視覺 12 小時鐘點制】
        為什麼不直接報經緯度或絕對方位 (東南西北)？
        因為對於正在走路的視障者，最直覺的相對座標系統是「以自己為中心的時鐘」。
        此函式將幾何學的 True Bearing (真方位角) 扣除玩家的 Heading (當前朝向)，
        得出 Relative Bearing，並透過 `bearing_to_clock_position` 轉換為「2點鐘方向」、「10點鐘方向」，
        這是整套系統能讓視障者「聽聲辨位」的核心演算法。
        """
        dist = haversine_distance(ref_lat, ref_lon, self.lat, self.lon)
        target_brng = calculate_bearing(ref_lat, ref_lon, self.lat, self.lon)
        rel_brng = relative_bearing(heading_deg, target_brng)
        clock = bearing_to_clock_position(rel_brng)
        cardinal = bearing_to_cardinal(target_brng)
        rel_dir = bearing_to_relative_direction(rel_brng)

        # 組裝可視化門牌地址 (清洗重複「號」字尾)
        formatted_addr = self.address
        if not formatted_addr and self.street:
            clean_hn = str(self.housenumber).rstrip("號")
            formatted_addr = f"{self.street} {clean_hn}號".strip() if self.housenumber else self.street

        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "lat": self.lat,
            "lon": self.lon,
            "distance_m": round(dist, 1),
            "bearing_deg": round(target_brng, 1),
            "relative_bearing_deg": round(rel_brng, 1),
            "clock_position": clock,
            "cardinal_direction": cardinal,
            "relative_direction": rel_dir,
            "phone": self.phone,
            "website": self.website,
            "opening_hours": self.opening_hours,
            "wheelchair": self.wheelchair,
            "level": self.level,
            "cuisine": self.cuisine,
            "brand": self.brand,
            "payment": self.payment,
            "takeaway": self.takeaway,
            "address": formatted_addr,
            "street": self.street,
            "housenumber": self.housenumber,
            "floor": self.floor,
            "legal_name": self.legal_name,
            "business_desc": self.business_desc,
            "tags": self.tags
        }


class WorldModel:
    """
    【數位雙生世界模型 (Digital Twin World Model)】
    這是 nmap 系統的最底層大腦。
    為什麼需要自己維護一套 Graph 與 R-Tree？
    如果每次玩家移動 1 公尺，都去查 SQLite 或呼叫外部 API，延遲會太高。
    因此我們在玩家一落地時，就將周遭的街道載入 `NetworkX (圖學模型)`，
    並將 POI 載入 `R-Tree (空間索引結構)`。
    有了 R-Tree，我們可以達成 O(log N) 的極速碰撞與半徑檢索，讓「踏步」的運算壓在 22 毫秒內。
    """

    def __init__(self):
        self.road_graph = nx.MultiDiGraph()
        self.roads: List[Dict[str, Any]] = []
        self.pois: List[SpatialPOI] = []
        self.crossings: List[Dict[str, Any]] = []
        self.traffic_signals: List[Dict[str, Any]] = []
        self.transit_stops: List[Dict[str, Any]] = []
        self.buildings: List[Dict[str, Any]] = []
        self.enclosing_areas: List[Dict[str, Any]] = []
        self.house_numbers: List[Dict[str, Any]] = []
        
        # Spatial Grid indices（44m 微網格加速查詢）
        self.poi_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.road_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.building_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.area_rtree = GridSpatialIndex(cell_size_deg=AREA_GRID_CELL_SIZE_DEG)
        self.crossing_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.traffic_signal_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.junction_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.house_number_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)

        # 微型無障礙設施空間索引 (車擋柱/出入口/階梯/公眾微設施)
        self.barrier_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.entrance_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.steps_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
        self.micro_amenity_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)

        self.barriers: List[Dict[str, Any]] = []
        self.entrances: List[Dict[str, Any]] = []
        self.steps: List[Dict[str, Any]] = []
        self.micro_amenities: List[Dict[str, Any]] = []
        
        self.poi_fetcher = RealPoiFetcher()
        self.next_external_poi_id = 1000000
        self.rtree_lock = threading.Lock()

        # 台灣專屬公共服務與無障礙導引管理器 (SPaT號誌/變電箱雷達/捷運專屬電梯/HMM地圖匹配)
        self.signal_manager = TaiwanSignalManager()
        self.hazard_scanner = SidewalkHazardScanner()
        self.mrt_directory = MrtAccessibilityDirectory()
        self.hmm_matcher = HmmMapMatcher()
        self.last_road_name = ""

    def match_road_hmm(
        self,
        lat: float,
        lon: float,
        user_heading: Optional[float] = None,
        radius_m: float = 35.0
    ) -> Tuple[Optional[Dict[str, Any]], float, float, str]:
        """
        【隱馬爾可夫拓撲地圖匹配 (HMM Map Matching)】
        利用維特比動態規劃綜合發射機率與路網拓撲轉移機率，
        在巷弄密集區徹底消除平行道路左右橫跳的乒乓效應！
        """
        if not self.roads:
            return None, lat, lon, "center"

        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        r_deg_lon = radius_m / (111139.0 * cos_lat)
        r_deg_lat = radius_m / 111139.0
        bounds = (lon - r_deg_lon, lat - r_deg_lat, lon + r_deg_lon, lat + r_deg_lat)

        candidates = [item.object for item in self.road_rtree.intersection(bounds, objects=True)]
        return self.hmm_matcher.match(lat, lon, user_heading, candidates, road_graph=self.road_graph)

    def get_signal_safety(self, lat: float, lon: float, heading_deg: float, radius_m: float = 28.0) -> Optional[Dict[str, Any]]:
        """取得前方路口交通號誌時制 (SPaT) 與有聲號誌 (APS)"""
        return self.signal_manager.get_nearby_signal_safety(lat, lon, heading_deg, radius_m)

    def get_nearby_traffic_signals(self, lat: float, lon: float, heading_deg: float, radius_m: float = 50.0) -> List[Dict[str, Any]]:
        """
        【查詢周遭所有交通號誌（紅綠燈、行人專用號誌、按鈕號誌、有聲號誌、閃光號誌）】
        作用：回傳方圓 radius_m 內之所有交通號誌，依距離排序，提供鐘點方向、按鈕導引與親切白話提示。
        """
        return self.signal_manager.get_nearby_signals(lat, lon, heading_deg, radius_m=radius_m)

    def get_sidewalk_hazards(self, lat: float, lon: float, heading_deg: float, max_dist_m: float = 12.0) -> List[Dict[str, Any]]:
        """取得前方人行道實體障礙物 (變電箱、消防栓、段差)"""
        return self.hazard_scanner.scan_forward_corridor(lat, lon, heading_deg, max_dist_m)

    def get_mrt_accessible_exits(self, lat: float, lon: float, heading_deg: float, radius_m: float = 300.0) -> List[Dict[str, Any]]:
        """取得周遭捷運出入口並優先標示專屬無障礙電梯"""
        return self.mrt_directory.get_nearby_mrt_exits(lat, lon, heading_deg, radius_m)

    def build_from_osm(self, parsed_data: Dict[str, Any], ref_lat: Optional[float] = None, ref_lon: Optional[float] = None):
        """
        【從 OSM 結構化數據構建數位雙生空間模型】
        作用：
        1. 重置 R-Tree 空間索引，防止搬移地點時記憶體洩漏或出現前一個區域的幽靈設施。
        2. 建立 POI、道路網 (NetworkX Graph)、建築物、路口節點與斑馬線的空間網格索引。
        3. 在背景 Daemon 執行緒中非同步拉取 Overture / TDX 政府真實店家資料注入模型。
        4. 呼叫 gc.collect() 即時釋放暫存 JSON 結構，維護記憶體健康。
        """
        with self.rtree_lock:
            self.poi_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.road_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.building_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.area_rtree = GridSpatialIndex(cell_size_deg=AREA_GRID_CELL_SIZE_DEG)
            self.crossing_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.traffic_signal_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.junction_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.house_number_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.barrier_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.entrance_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.steps_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.micro_amenity_rtree = GridSpatialIndex(cell_size_deg=GRID_CELL_SIZE_DEG)
            self.next_external_poi_id = 1000000
            self.hmm_matcher.reset()

        self.roads = parsed_data.get("roads", [])
        self.crossings = parsed_data.get("crossings", [])
        self.traffic_signals = parsed_data.get("traffic_signals", [])
        self.transit_stops = parsed_data.get("transit_stops", [])
        self.buildings = parsed_data.get("buildings", [])
        self.enclosing_areas = parsed_data.get("enclosing_areas", [])
        self.house_numbers = parsed_data.get("house_numbers", [])
        self.barriers = parsed_data.get("barriers", [])
        self.entrances = parsed_data.get("entrances", [])
        self.steps = parsed_data.get("steps", [])
        self.micro_amenities = parsed_data.get("micro_amenities", [])

        # 構建 POI 列表與空間網格索引
        raw_pois = parsed_data.get("pois", [])
        self.pois = []
        seen_hn_keys = {(h.get("housenumber"), h.get("lat")) for h in self.house_numbers}
        p_idx = 0
        for p in raw_pois:
            sp = SpatialPOI(p)
            self.pois.append(sp)
            with self.rtree_lock:
                self.poi_rtree.insert(p_idx, (sp.lon, sp.lat, sp.lon, sp.lat), obj=sp)
            p_idx += 1

            # 【方案 A 核心】：若 OSM POI 帶有門牌或地址標籤，同步納入門牌清單 (O(1) 雜湊查重)
            p_tags = p.get("tags", {}) if isinstance(p, dict) else getattr(p, "tags", {})
            p_hn = p_tags.get("addr:housenumber", "")
            p_st = p_tags.get("addr:street", "")
            if not p_hn and p_tags.get("address"):
                m = re.search(r'([^\d市區鄉鎮]+?(?:路|街|大道|巷))?.*?(\d+(?:[之\-]\d+)?|[一二三四五六七八九十]+)號', p_tags["address"])
                if m:
                    p_st = p_st or m.group(1) or ""
                    p_hn = m.group(2) or ""
            if p_hn:
                hn_key = (p_hn, sp.lat)
                if hn_key not in seen_hn_keys:
                    seen_hn_keys.add(hn_key)
                    self.house_numbers.append({
                        "id": p.get("id") if isinstance(p, dict) else getattr(p, "id", None),
                        "housenumber": p_hn,
                        "street": p_st,
                        "name": sp.name,
                        "lat": sp.lat,
                        "lon": sp.lon,
                        "tags": p_tags
                    })

        # 若公共運輸站點不在 POI 中，追加建置
        for ts in self.transit_stops:
            sp = SpatialPOI({
                "id": ts["id"],
                "name": ts["name"],
                "category": ts["transit_type"],
                "lat": ts["lat"],
                "lon": ts["lon"],
                "tags": ts.get("tags", {})
            })
            self.pois.append(sp)
            with self.rtree_lock:
                self.poi_rtree.insert(p_idx, (sp.lon, sp.lat, sp.lon, sp.lat), obj=sp)
            p_idx += 1

        # 構建道路拓撲圖 (NetworkX Graph) 與道路空間索引
        self.road_graph.clear()
        r_idx = 0
        for road in self.roads:
            geom = road["geometry"]
            if len(geom) < 2:
                continue
            bounds = get_line_bounds(geom)
            self.road_rtree.insert(r_idx, bounds, obj=road)
            r_idx += 1

            # 將道路折線頂點加到 NetworkX 有向拓撲圖中
            node_ids = road.get("node_ids", [])
            raw_road_name = road.get("name", "")
            if not raw_road_name or re.match(r'^(?:level\s*)?[Bb\d]+[Ff樓層]?$', str(raw_road_name).strip(), re.IGNORECASE):
                raw_road_name = "人行步道" if road.get("highway_type") in ["footway", "pedestrian", "path", "steps"] else "無名巷弄"
                road["name"] = raw_road_name

            for i in range(len(geom) - 1):
                u_lat, u_lon = geom[i]
                v_lat, v_lon = geom[i+1]
                u_id = node_ids[i] if i < len(node_ids) else f"pt_{u_lat}_{u_lon}"
                v_id = node_ids[i+1] if i+1 < len(node_ids) else f"pt_{v_lat}_{v_lon}"

                dist = haversine_distance(u_lat, u_lon, v_lat, v_lon)
                brng = calculate_bearing(u_lat, u_lon, v_lat, v_lon)

                self.road_graph.add_node(u_id, lat=u_lat, lon=u_lon)
                self.road_graph.add_node(v_id, lat=v_lat, lon=v_lon)
                self.road_graph.add_edge(u_id, v_id, weight=dist, name=raw_road_name, bearing=brng, road=road)
                
                # 若非單行道，加入反向邊
                if road.get("oneway") != "yes":
                    rev_brng = (brng + 180.0) % 360.0
                    self.road_graph.add_edge(v_id, u_id, weight=dist, name=raw_road_name, bearing=rev_brng, road=road)

        # 1. 率先構建交通號誌空間索引 (供路口智能關聯，全面融合 OSM 現場號誌與全台 5.6 萬座號誌)
        ts_idx = 0
        seen_sig_coords = set()
        for ts in self.traffic_signals:
            self.traffic_signal_rtree.insert(ts_idx, (ts["lon"], ts["lat"], ts["lon"], ts["lat"]), obj=ts)
            ts_idx += 1
            seen_sig_coords.add((round(ts["lat"], 5), round(ts["lon"], 5)))
            has_sound = ts.get("has_sound", False) or ts.get("sound") in ("yes", "acoustic", "buzzer")
            self.signal_manager.add_signal({
                "id": f"OSM_SIG_{ts['id']}",
                "intersection_name": ts.get("name") or "現場交通號誌",
                "lat": ts["lat"],
                "lon": ts["lon"],
                "has_aps": has_sound,
                "ew_sound": "鳥鳴聲",
                "ns_sound": "布穀鳥聲",
                "has_button": ts.get("has_button", False),
                "button_pole": "右側號誌桿" if ts.get("has_button") else "",
                "button_height_cm": 110,
                "has_tactile_arrow": False,
                "has_refuge_island": False,
                "is_signalized": True,
                "is_connected_spat": False
            })

        # 從離線號誌資料庫同步注入本區域之所有紅綠燈至空間索引
        sig_ref_lat = ref_lat or (self.roads[0]["geometry"][0][0] if self.roads and len(self.roads[0].get("geometry", [])) > 0 else None)
        sig_ref_lon = ref_lon or (self.roads[0]["geometry"][0][1] if self.roads and len(self.roads[0].get("geometry", [])) > 0 else None)
        if sig_ref_lat is not None and sig_ref_lon is not None:
            offline_signals = self.signal_manager.find_all_signals_near(sig_ref_lat, sig_ref_lon, max_dist_m=350.0)
            for osig in offline_signals:
                coord_key = (round(osig["lat"], 5), round(osig["lon"], 5))
                if coord_key not in seen_sig_coords:
                    seen_sig_coords.add(coord_key)
                    self.traffic_signal_rtree.insert(ts_idx, (osig["lon"], osig["lat"], osig["lon"], osig["lat"]), obj={
                        "id": osig["id"],
                        "name": osig.get("intersection_name", "紅綠燈號誌"),
                        "lat": osig["lat"],
                        "lon": osig["lon"],
                        "sound": "yes" if osig.get("has_aps") else "no",
                        "has_sound": osig.get("has_aps", False),
                        "has_button": osig.get("has_button", False),
                        "signal_type": "視障有聲號誌" if osig.get("has_aps") else "紅綠燈號誌",
                        "tags": {"highway": "traffic_signals"}
                    })
                    ts_idx += 1

        # 2. 率先構建斑馬線空間索引 (供路口庇護島智能關聯)
        c_idx = 0
        for c in self.crossings:
            c_lat = c["lat"]
            c_lon = c["lon"]
            self.crossing_rtree.insert(c_idx, (c_lon, c_lat, c_lon, c_lat), obj=c)
            c_idx += 1

        # 3. 構建路口節點空間索引：
        # 關鍵修正：必須使用「無向實體相鄰鄰居數 (Physical Degree)」！
        # 在 MultiDiGraph 中，雙向道路的直線中間點其有向度數為 4（2 入 2 出），過去被誤判為十字路口。
        # 真正的實體路口，其不重複實體相鄰節點數必須 >= 3（3 為 T 字/岔路口，4 為十字路口，5+ 為多向圓環/路口）。
        # 並全時注入「交通號誌 (Traffic Signals)」、「視障有聲號誌 (APS)」與「行人庇護島 (Refuge Island)」
        j_idx = 0
        for node_id in self.road_graph.nodes:
            physical_neighbors = (set(self.road_graph.predecessors(node_id)) | set(self.road_graph.successors(node_id))) - {node_id}
            physical_degree = len(physical_neighbors)
            if physical_degree >= 3:
                node_data = self.road_graph.nodes[node_id]
                n_lat, n_lon = node_data["lat"], node_data["lon"]
                cos_n_lat = max(math.cos(math.radians(n_lat)), 0.1)

                # 提取此路口相連之道路名稱與類型，用於防止巷弄號誌跨路口污染
                connected_road_names = set()
                road_types = []
                for neighbor in physical_neighbors:
                    for u, v in [(node_id, neighbor), (neighbor, node_id)]:
                        if self.road_graph.has_edge(u, v):
                            edge_data = self.road_graph[u][v]
                            r_name = edge_data.get("name", "")
                            if r_name and not r_name.startswith("無名"):
                                connected_road_names.add(r_name)
                            road_types.append(edge_data.get("type", "residential"))

                is_narrow_alley_junction = bool(road_types and all(t in ("residential", "service", "living_street", "footway", "path", "unclassified") for t in road_types))

                # A. 查詢官方有聲號誌資料庫 (TaiwanSignalManager)
                # 【防污染安全機制】：小巷弄半徑緊縮至 16m；幹道允許 32m 但若距離 > 18m 必須驗證路名相符
                search_sig_dist = 16.0 if is_narrow_alley_junction else 32.0
                official_sig = self.signal_manager.find_signal_near(n_lat, n_lon, max_dist_m=search_sig_dist)
                if official_sig:
                    sig_dist = haversine_distance(n_lat, n_lon, official_sig["lat"], official_sig["lon"])
                    if sig_dist > 18.0:
                        name_matches = False
                        sig_int_name = official_sig.get("intersection_name", "")
                        for cr in connected_road_names:
                            if len(cr) >= 2 and cr in sig_int_name:
                                name_matches = True
                                break
                        if not name_matches:
                            # 距離大於 18m 且路名完全不吻合，判定為相鄰主幹道之跨路口雜訊，予以排除
                            official_sig = None

                # B. 查詢現場 28 米內實體號誌桿 (巷弄上限 18m)
                has_osm_signal = False
                osm_sound_yes = False
                max_osm_sig_dist = 18.0 if is_narrow_alley_junction else 28.0
                sig_radius_deg_lon = max_osm_sig_dist / (111139.0 * cos_n_lat)
                sig_radius_deg_lat = max_osm_sig_dist / 111139.0
                s_bounds = (n_lon - sig_radius_deg_lon, n_lat - sig_radius_deg_lat, n_lon + sig_radius_deg_lon, n_lat + sig_radius_deg_lat)
                for s_item in self.traffic_signal_rtree.intersection(s_bounds, objects=True):
                    s_obj = s_item.object
                    if haversine_distance(n_lat, n_lon, s_obj["lat"], s_obj["lon"]) <= max_osm_sig_dist:
                        has_osm_signal = True
                        if s_obj.get("sound") in ("yes", "acoustic", "buzzer"):
                            osm_sound_yes = True

                # C. 查詢現場 25 米內斑馬線與庇護島
                has_crossing = False
                has_refuge_island = False
                c_radius_deg_lon = 25.0 / (111139.0 * cos_n_lat)
                c_radius_deg_lat = 25.0 / 111139.0
                cr_bounds = (n_lon - c_radius_deg_lon, n_lat - c_radius_deg_lat, n_lon + c_radius_deg_lon, n_lat + c_radius_deg_lat)
                for cr_item in self.crossing_rtree.intersection(cr_bounds, objects=True):
                    cr_obj = cr_item.object
                    if haversine_distance(n_lat, n_lon, cr_obj["lat"], cr_obj["lon"]) <= 25.0:
                        has_crossing = True
                        cr_tags = cr_obj.get("tags", {})
                        if cr_tags.get("crossing:island") in ("yes", "separate") or cr_tags.get("traffic_calming") == "island":
                            has_refuge_island = True
                        if cr_obj.get("crossing_signals") in ("yes", "traffic_signals"):
                            has_osm_signal = True

                is_signalized = bool(official_sig) or has_osm_signal
                has_aps = (official_sig and official_sig.get("has_aps")) or osm_sound_yes
                if official_sig and official_sig.get("has_refuge_island"):
                    has_refuge_island = True

                sound_desc = ""
                if has_aps:
                    if official_sig:
                        sound_desc = f"{official_sig.get('ns_sound', '布穀鳥聲')} / {official_sig.get('ew_sound', '鳥鳴聲')}"
                    else:
                        sound_desc = "設有有聲號誌"

                junction_meta = {
                    "is_signalized": is_signalized,
                    "has_aps": has_aps,
                    "sound_desc": sound_desc,
                    "has_refuge_island": has_refuge_island,
                    "has_crossing": has_crossing,
                    "has_button": official_sig.get("has_button", False) if official_sig else False,
                    "button_guide": official_sig.get("button_guide", "") if official_sig else "",
                    "signal_name": official_sig.get("intersection_name", "") if official_sig else ""
                }

                self.junction_rtree.insert(j_idx, (n_lon, n_lat, n_lon, n_lat), obj=(node_id, physical_degree, n_lat, n_lon, junction_meta))
                j_idx += 1

        # 4. 構建大樓輪廓空間索引（建表階段預先快取顯示名稱與中心點，避免查詢熱路徑重複計算）
        b_idx = 0
        for b in self.buildings:
            geom = b.get("geometry", [])
            if len(geom) >= 3:
                min_lat = min(p[0] for p in geom)
                max_lat = max(p[0] for p in geom)
                min_lon = min(p[1] for p in geom)
                max_lon = max(p[1] for p in geom)
                bounds = (min_lon, min_lat, max_lon, max_lat)
                b["cached_lat"] = sum(p[0] for p in geom) / len(geom)
                b["cached_lon"] = sum(p[1] for p in geom) / len(geom)
            else:
                c_lat = b.get("center_lat") or b.get("lat") or 0.0
                c_lon = b.get("center_lon") or b.get("lon") or 0.0
                bounds = (c_lon, c_lat, c_lon, c_lat)
                b["cached_lat"] = c_lat
                b["cached_lon"] = c_lon

            t = b.get("tags", {}) if isinstance(b, dict) else {}
            raw_bname = str(b.get("name") or t.get("name") or t.get("name:zh") or t.get("description") or "").strip()
            if not raw_bname or raw_bname.lower() in GENERIC_BUILDING_TAGS:
                street = t.get("addr:street") or t.get("street") or ""
                hn = t.get("addr:housenumber") or t.get("housenumber") or ""
                if street and hn:
                    b["resolved_display_name"] = f"{street}{hn}號 (大樓)"
                elif hn:
                    b["resolved_display_name"] = f"{hn}號 (大樓)"
                else:
                    b["resolved_display_name"] = ""
            else:
                b["resolved_display_name"] = raw_bname

            self.building_rtree.insert(b_idx, bounds, obj=b)
            b_idx += 1

        # 4.1 構建大型封閉場域 (公園/校園/醫院/社區大樓聚落) 空間索引
        a_idx = 0
        for a in self.enclosing_areas:
            geom = a.get("geometry", [])
            if len(geom) >= 3:
                min_lat = min(p[0] for p in geom)
                max_lat = max(p[0] for p in geom)
                min_lon = min(p[1] for p in geom)
                max_lon = max(p[1] for p in geom)
                bounds = (min_lon, min_lat, max_lon, max_lat)
                self.area_rtree.insert(a_idx, bounds, obj=a)
                a_idx += 1

        # 5. 構建門牌空間索引
        hn_idx = 0
        for hn in self.house_numbers:
            self.house_number_rtree.insert(hn_idx, (hn["lon"], hn["lat"], hn["lon"], hn["lat"]), obj=hn)
            hn_idx += 1

        # 6. 構建車擋路障空間索引與動態注入避障雷達
        b_idx = 0
        for b in self.barriers:
            b_lat = b.get("lat")
            b_lon = b.get("lon")
            if b_lat is not None and b_lon is not None:
                self.barrier_rtree.insert(b_idx, (b_lon, b_lat, b_lon, b_lat), obj=b)
                b_idx += 1
        self.hazard_scanner.set_dynamic_hazards(self.barriers)

        # 7. 構建建物大門與出入口空間索引
        e_idx = 0
        for ent in self.entrances:
            e_lat = ent.get("lat")
            e_lon = ent.get("lon")
            if e_lat is not None and e_lon is not None:
                self.entrance_rtree.insert(e_idx, (e_lon, e_lat, e_lon, e_lat), obj=ent)
                e_idx += 1

        # 8. 構建階梯與台階空間索引
        st_idx = 0
        for st in self.steps:
            c_lat = st.get("center_lat") or (st["geometry"][0][0] if st.get("geometry") else None)
            c_lon = st.get("center_lon") or (st["geometry"][0][1] if st.get("geometry") else None)
            if c_lat is not None and c_lon is not None:
                self.steps_rtree.insert(st_idx, (c_lon, c_lat, c_lon, c_lat), obj=st)
                st_idx += 1

        # 9. 構建公共微型設施 (飲水機/長椅/公廁/郵筒) 空間索引
        ma_idx = 0
        for ma in self.micro_amenities:
            ma_lat = ma.get("lat")
            ma_lon = ma.get("lon")
            if ma_lat is not None and ma_lon is not None:
                self.micro_amenity_rtree.insert(ma_idx, (ma_lon, ma_lat, ma_lon, ma_lat), obj=ma)
                ma_idx += 1

        # 1. 瞬間從本地離線資料庫（Overture + Gov）載入地標（~2ms 零延遲注入）
        target_ref_lat = ref_lat
        target_ref_lon = ref_lon
        if target_ref_lat is None or target_ref_lon is None:
            if self.roads and len(self.roads[0].get("geometry", [])) > 0:
                target_ref_lat = self.roads[0]["geometry"][0][0]
                target_ref_lon = self.roads[0]["geometry"][0][1]

        if target_ref_lat is not None and target_ref_lon is not None:
            try:
                offline_pois = self.poi_fetcher.fetch_offline_pois(target_ref_lat, target_ref_lon, radius_deg=OFFLINE_POI_QUERY_RADIUS_DEG)
                existing_keys = {(p.name, round(p.lat, 4), round(p.lon, 4)) for p in self.pois if hasattr(p, 'name')}
                with self.rtree_lock:
                    for p in offline_pois:
                        name = p.get('name')
                        key = (name, round(p.get('lat', 0.0), 4), round(p.get('lon', 0.0), 4))
                        if name and key not in existing_keys:
                            existing_keys.add(key)
                            sp = SpatialPOI(p)
                            self.pois.append(sp)
                            self.poi_rtree.insert(self.next_external_poi_id, (sp.lon, sp.lat, sp.lon, sp.lat), obj=sp)
                            self.next_external_poi_id += 1

                            # 【方案 A 核心】：將離線資料庫中帶有真實門牌地址的店家同步納入門牌空間索引
                            p_tags = sp.tags
                            p_hn = p_tags.get("addr:housenumber", "")
                            p_st = p_tags.get("addr:street", "")
                            if p_hn:
                                hn_obj = {
                                    "id": sp.id,
                                    "housenumber": p_hn,
                                    "street": p_st,
                                    "name": sp.name,
                                    "lat": sp.lat,
                                    "lon": sp.lon,
                                    "tags": p_tags
                                }
                                self.house_numbers.append(hn_obj)
                                self.house_number_rtree.insert(len(self.house_numbers), (sp.lon, sp.lat, sp.lon, sp.lat), obj=hn_obj)
            except Exception as e:
                import logging
                logging.warning(f"Offline POI sync injection error: {e}")

            # 2. 在背景非同步執行食記爬蟲補充最新餐飲評價
            def fetch_and_inject_online():
                try:
                    for page in range(1, 3):
                        online_pois = self.poi_fetcher._fetch_ifoodie_page(target_ref_lat, target_ref_lon, page)
                        with self.rtree_lock:
                            for p in online_pois:
                                name = p.get('name')
                                key = (name, round(p.get('lat', 0.0), 4), round(p.get('lon', 0.0), 4))
                                if name and key not in existing_keys:
                                    existing_keys.add(key)
                                    sp = SpatialPOI(p)
                                    self.pois.append(sp)
                                    self.poi_rtree.insert(self.next_external_poi_id, (sp.lon, sp.lat, sp.lon, sp.lat), obj=sp)
                                    self.next_external_poi_id += 1
                except Exception as e:
                    import logging
                    logging.warning(f"Background online POI fetch error: {e}")
            
            threading.Thread(target=fetch_and_inject_online, daemon=True).start()

        # 即時釋放 JVM/Python 暫存記憶體
        gc.collect()

    def reload_real_pois(self, lat: float, lon: float, radius_deg: float = 0.012) -> int:
        """
        【手動或下載完成後即時重新載入全台離線資料庫地標】
        作用：在使用者下載完離線資料庫或主動刷新時，立即將數千間真實店家注入 R-Tree 空間索引。
        """
        try:
            external_pois = self.poi_fetcher.fetch_real_pois(lat, lon, pages=3, radius_deg=radius_deg)
            existing_keys = {(p.name, round(p.lat, 4), round(p.lon, 4)) for p in self.pois if hasattr(p, 'name')}
            added_count = 0
            
            with self.rtree_lock:
                for p in external_pois:
                    name = p.get('name')
                    key = (name, round(p.get('lat', 0.0), 4), round(p.get('lon', 0.0), 4))
                    if name and key not in existing_keys:
                        existing_keys.add(key)
                        sp = SpatialPOI(p)
                        self.pois.append(sp)
                        self.poi_rtree.insert(self.next_external_poi_id, (sp.lon, sp.lat, sp.lon, sp.lat), obj=sp)
                        self.next_external_poi_id += 1
                        added_count += 1

                        # 【方案 A 核心】：將離線資料庫中帶有真實門牌地址的店家同步納入門牌空間索引
                        p_tags = sp.tags
                        p_hn = p_tags.get("addr:housenumber", "")
                        p_st = p_tags.get("addr:street", "")
                        if p_hn:
                            hn_obj = {
                                "id": sp.id,
                                "housenumber": p_hn,
                                "street": p_st,
                                "name": sp.name,
                                "lat": sp.lat,
                                "lon": sp.lon,
                                "tags": p_tags
                            }
                            self.house_numbers.append(hn_obj)
                            self.house_number_rtree.insert(len(self.house_numbers), (sp.lon, sp.lat, sp.lon, sp.lat), obj=hn_obj)
                        
            print(f"[WorldModel] Injected {added_count} new offline POIs into spatial index. Total: {len(self.pois)}")
        except Exception as e:
            import logging
            logging.warning(f"Failed to reload real pois: {e}")
        return len(self.pois)

    def find_nearest_road(self, lat: float, lon: float, user_heading: Optional[float] = None, current_road_name: str = "") -> Tuple[Optional[Dict[str, Any]], float]:
        """
        【搜尋距離座標最近的道路折線】
        作用：透過空間網格索引快速過濾方圓 150 公尺內的道路折線，計算精確垂直距離。
        【防小巷側吸與方向感知機制】：
        若使用者提供行進朝向 (user_heading)，道路走向與使用者朝向垂直（如橫向小巷）時予以加權懲罰，
        防止走在主幹道人行道過巷口時被橫向小巷誤吸，造成路名與路口報讀顛倒。
        """
        if not self.roads:
            return None, 999999.0

        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        radius_deg_lon = 150.0 / (111139.0 * cos_lat)
        radius_deg_lat = 150.0 / 111139.0
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)
        min_cost = 999999.0
        best_dist = 999999.0
        best_road = None

        for road in self.road_rtree.query_raw(bounds):
            geom = road.get("geometry", [])
            if len(geom) < 2:
                continue
            
            dist, proj_lat, proj_lon = find_closest_point_on_line(lat, lon, geom)
            cost = dist

            # 方向感知加權：若提供行進方向且非靜止
            if user_heading is not None and user_heading >= 0 and len(geom) >= 2:
                # 計算道路總走向
                seg_bearing = calculate_bearing(geom[0][0], geom[0][1], geom[-1][0], geom[-1][1])
                diff = abs((user_heading - seg_bearing + 180.0) % 360.0 - 180.0)
                axis_diff = min(diff, 180.0 - diff) # 0°=平行, 90°=垂直

                r_name = road.get("name", "")
                r_hw = road.get("highway_type", "")
                is_path_type = r_hw in ["footway", "pedestrian", "path", "steps"] or any(k in r_name for k in ["步道", "小徑", "通道", "巷弄通道"])

                if axis_diff > 55.0:
                    # 與前進方向垂直的橫向小巷，施加距離懲罰，杜絕側吸
                    cost = dist * 2.5 + 4.0
                elif axis_diff < 35.0:
                    # 與前進方向平行的道路給予加分優先吸附
                    cost = dist * 0.85

                # 【P3 修復：主幹道慣性維持與平行人行步道防側吸】
                # 當前已在具名道路（如北新路）上時：
                if current_road_name:
                    if r_name == current_road_name and dist <= 20.0:
                        # 既有幹道賦予強慣性，大幅降低切換抖動
                        cost *= 0.50
                    elif is_path_type and dist <= 18.0 and not any(k in current_road_name for k in ["步道", "小徑", "通道"]):
                        # 候選路為平行人行步道/社區步道，但使用者已在實體幹道上行走（如走在北新路人行道）：
                        # 施加側向加權懲罰，防止步道因離路側近一公尺就搶奪主幹道路名！
                        cost *= 1.85

            if cost < min_cost:
                min_cost = cost
                best_dist = dist
                best_road = road

        return best_road, best_dist

    def resolve_poi_address_by_consensus(self, poi_lat: float, poi_lon: float, street: str = "", housenumber: str = "") -> str:
        """
        【門牌地址空間共識仲裁 (Neighborhood Address Consensus)】
        作用：
        1. 若 POI 本身已記載 street，且有 housenumber，直接返回真實門牌地址。
        2. 若 POI 位於十字路口三角窗（如北新路與淡金路交叉口），透過周遭 50 公尺內實體門牌之路名多數決投票，
           消除因幾何折線數十公分誤差導致誤判為另一條大馬路的現象。
        3. 若該道路周遭有實體門牌，精確標註「近 XX號，無登錄門牌」，讓視障者清楚得知相對門牌位置。
        """
        clean_hn = str(housenumber or "").strip().rstrip("號")
        if street and street not in ("未命名道路", "無名路"):
            return f"{street} {clean_hn}號" if clean_hn else f"{street} (未登錄門牌)"

        # 搜尋方圓 25 米內所有具名候選道路
        cos_lat = max(math.cos(math.radians(poi_lat)), 0.1)
        r_deg_lon = 25.0 / (111139.0 * cos_lat)
        r_deg_lat = 25.0 / 111139.0
        r_bounds = (poi_lon - r_deg_lon, poi_lat - r_deg_lat, poi_lon + r_deg_lon, poi_lat + r_deg_lat)

        candidate_roads = []
        min_dist = 9999.0
        for item in self.road_rtree.intersection(r_bounds, objects=True):
            r = item.object
            geom = r.get("geometry", [])
            if len(geom) < 2:
                continue
            d, _, _ = find_closest_point_on_line(poi_lat, poi_lon, geom)
            name = r.get("name")
            if d <= 25.0 and name and name not in ("未命名道路", "無名路"):
                candidate_roads.append((d, name))
                if d < min_dist:
                    min_dist = d

        if not candidate_roads:
            return "周遭道路 (未登錄門牌)"

        candidate_roads.sort()

        # 檢索方圓 50 米內周遭實體門牌，統計各路名票數與最近門牌號
        hn_deg_lon = 50.0 / (111139.0 * cos_lat)
        hn_deg_lat = 50.0 / 111139.0
        hn_bounds = (poi_lon - hn_deg_lon, poi_lat - hn_deg_lat, poi_lon + hn_deg_lon, poi_lat + hn_deg_lat)

        hn_votes: Dict[str, int] = {}
        closest_hn_per_street: Dict[str, Tuple[float, str]] = {}
        for h_item in self.house_number_rtree.intersection(hn_bounds, objects=True):
            h = h_item.object
            d = haversine_distance(poi_lat, poi_lon, h["lat"], h["lon"])
            st = h.get("street")
            num = str(h.get("housenumber", "")).strip().rstrip("號")
            if d <= 50.0 and st and num:
                hn_votes[st] = hn_votes.get(st, 0) + 1
                if st not in closest_hn_per_street or d < closest_hn_per_street[st][0]:
                    closest_hn_per_street[st] = (d, num)

        # 在距離最接近的前段道路中 (min_dist + 8.5m 內，包含大路口不同車道折線)，依門牌多數決共識仲裁
        close_road_names = list(dict.fromkeys([r_name for d, r_name in candidate_roads if d <= min_dist + 8.5]))

        best_road = candidate_roads[0][1]
        max_votes = 0
        voted_road = None
        for r_name in close_road_names:
            votes = hn_votes.get(r_name, 0)
            if votes > max_votes:
                max_votes = votes
                voted_road = r_name

        final_road = voted_road if (voted_road and max_votes >= 2) else best_road

        if final_road in closest_hn_per_street:
            near_hn = closest_hn_per_street[final_road][1]
            return f"{final_road} (近 {near_hn}號，無登錄門牌)"
        else:
            return f"{final_road} (未登錄門牌)"

    def get_nearby_pois(
        self,
        lat: float,
        lon: float,
        heading_deg: float,
        radius_m: float = 60.0,
        category: Optional[str] = None,
        target_floor: Optional[str] = None,
        max_results: Optional[int] = None,
        skip_address_consensus: bool = False
    ) -> List[Dict[str, Any]]:
        """
        【查詢半徑 radius_m 內的所有店家、設施與地標大樓 (O(N) 分桶去重極速版)】
        優化重點：
        1. 使用 query_raw 零包裝查詢並以局部平面 dx/dy 提早剪枝，免去 80% 三角函數開銷。
        2. 修復原本算出 is_dup 卻漏寫 continue 的去重漏判 Bug，並將 O(N^2) 去重升級為 O(N) 名稱分桶。
        3. 僅對 <= 40m 的近距無地址店家執行門牌共識仲裁，遠距店家跳過全區投票。
        """
        results: List[Dict[str, Any]] = []
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        m_per_lat = METERS_PER_DEG_LAT
        m_per_lon = METERS_PER_DEG_LAT * cos_lat
        radius_deg_lon = radius_m / m_per_lon
        radius_deg_lat = radius_m / m_per_lat
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)
        category_lower = category.lower() if category else None
        target_floor_upper = target_floor.strip().upper() if target_floor else None
        radius_sq = radius_m * radius_m

        seen_poi_by_name: Dict[str, List[Tuple[float, float]]] = {}
        seen_bldg_by_name: Dict[str, List[Tuple[float, float]]] = {}

        with self.rtree_lock:
            # 1. 檢索周遭店家與離線地標
            for poi in self.poi_rtree.query_raw(bounds):
                if poi.is_generic:
                    continue

                if category_lower:
                    if category_lower not in poi.category_lower and category_lower not in poi.clean_name_lower:
                        continue

                # 樓層垂直空間過濾 (消滅人在 2F 卻報讀 1F 店家的越級誤報)
                if target_floor_upper and poi.floor_upper and poi.floor_upper != target_floor_upper:
                    continue

                dx = (poi.lon - lon) * m_per_lon
                dy = (poi.lat - lat) * m_per_lat
                dist_sq = dx * dx + dy * dy
                if dist_sq > radius_sq:
                    continue

                clean_poi_name = poi.clean_name
                bucket = seen_poi_by_name.get(clean_poi_name)
                if bucket is not None:
                    is_dup = False
                    for ex, ey in bucket:
                        ddx = dx - ex
                        ddy = dy - ey
                        if ddx * ddx + ddy * ddy <= POI_DEDUP_RADIUS_SQ:
                            is_dup = True
                            break
                    if is_dup:
                        continue
                    bucket.append((dx, dy))
                else:
                    seen_poi_by_name[clean_poi_name] = [(dx, dy)]

                dist_m = math.sqrt(dist_sq)
                target_brng = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
                rel_brng = (target_brng - heading_deg + 360.0) % 360.0
                if rel_brng > 180.0:
                    rel_brng -= 360.0
                norm_deg = rel_brng if rel_brng >= 0.0 else rel_brng + 360.0
                clock_hr = int((norm_deg + 15.0) // 30.0) % 12
                if clock_hr == 0:
                    clock_hr = 12
                rel_dir = _REL_DIR_SECTORS[int((norm_deg + 22.5) // 45.0) % 8]
                cardinal = bearing_to_cardinal(target_brng)

                address = poi.address
                if not address and not skip_address_consensus and dist_m <= ADDRESS_CONSENSUS_MAX_DIST_M:
                    address = self.resolve_poi_address_by_consensus(
                        poi.lat, poi.lon, poi.street, poi.housenumber
                    )

                results.append({
                    "id": poi.id,
                    "name": clean_poi_name,
                    "category": poi.category,
                    "lat": poi.lat,
                    "lon": poi.lon,
                    "distance_m": round(dist_m, 1),
                    "bearing_deg": round(target_brng, 1),
                    "relative_bearing_deg": round(rel_brng, 1),
                    "clock_position": f"{clock_hr}點鐘方向",
                    "cardinal_direction": cardinal,
                    "relative_direction": rel_dir,
                    "phone": poi.phone,
                    "website": poi.website,
                    "opening_hours": poi.opening_hours,
                    "wheelchair": poi.wheelchair,
                    "level": poi.level,
                    "cuisine": poi.cuisine,
                    "brand": poi.brand,
                    "payment": poi.payment,
                    "takeaway": poi.takeaway,
                    "address": address,
                    "street": poi.street,
                    "housenumber": poi.housenumber,
                    "floor": poi.floor,
                    "legal_name": poi.legal_name,
                    "business_desc": poi.business_desc,
                    "tags": poi.tags
                })

            # 2. 同步納入周遭具名社區大樓與地標建築物
            for bldg in self.building_rtree.query_raw(bounds):
                if isinstance(bldg, dict):
                    b_name = bldg.get("resolved_display_name", "")
                    b_lat = bldg.get("cached_lat", lat)
                    b_lon = bldg.get("cached_lon", lon)
                else:
                    b_name = getattr(bldg, "name", "")
                    b_lat = getattr(bldg, "center_lat", getattr(bldg, "lat", lat))
                    b_lon = getattr(bldg, "center_lon", getattr(bldg, "lon", lon))

                if not b_name:
                    continue
                if category_lower and category_lower not in b_name.lower() and category_lower not in "landmark_and_historical_building":
                    continue

                dx = (b_lon - lon) * m_per_lon
                dy = (b_lat - lat) * m_per_lat
                dist_sq = dx * dx + dy * dy
                if dist_sq > radius_sq:
                    continue

                bucket = seen_bldg_by_name.get(b_name)
                if bucket is not None:
                    is_dup = False
                    for ex, ey in bucket:
                        ddx = dx - ex
                        ddy = dy - ey
                        if ddx * ddx + ddy * ddy <= BUILDING_DEDUP_RADIUS_SQ:
                            is_dup = True
                            break
                    if is_dup:
                        continue
                    bucket.append((dx, dy))
                else:
                    seen_bldg_by_name[b_name] = [(dx, dy)]

                dist_m = math.sqrt(dist_sq)
                target_brng = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
                rel_brng = (target_brng - heading_deg + 360.0) % 360.0
                if rel_brng > 180.0:
                    rel_brng -= 360.0
                norm_deg = rel_brng if rel_brng >= 0.0 else rel_brng + 360.0
                clock_hr = int((norm_deg + 15.0) // 30.0) % 12
                if clock_hr == 0:
                    clock_hr = 12
                rel_dir = _REL_DIR_SECTORS[int((norm_deg + 22.5) // 45.0) % 8]

                results.append({
                    "id": f"bldg_{b_name}_{round(b_lat,4)}",
                    "name": b_name,
                    "category": "landmark_and_historical_building",
                    "lat": b_lat,
                    "lon": b_lon,
                    "distance_m": round(dist_m, 1),
                    "bearing_deg": round(target_brng, 1),
                    "relative_bearing_deg": round(rel_brng, 1),
                    "clock_position": f"{clock_hr}點鐘方向",
                    "clock_direction": f"{clock_hr}點鐘方向",
                    "relative_direction": rel_dir,
                    "phone": "",
                    "website": "",
                    "opening_hours": "常態開放",
                    "wheelchair": "♿ 具備 1 樓平整入口",
                    "level": "1F",
                    "floor": "1F",
                    "address": b_name if "號" in b_name else "",
                    "tags": {"building": "residential"}
                })

        results.sort(key=lambda x: x["distance_m"])
        if max_results is not None and max_results > 0 and len(results) > max_results:
            return results[:max_results]
        return results

    def _detect_campus_or_park_context(self, lat: float, lon: float, radius_m: float = 80.0) -> Optional[str]:
        """
        【檢測當前位置是否處於大學校園、學校、公園綠地或社區內部之步道通道】
        作用：透過空間網格檢視使用者多邊形場域歸屬與周遭設施，自動識別所屬校園、公園或社區名稱，
        將生硬冷冰的「無名路 / 人行步道」自然晉級為「淡江大學校園步道」、「大安森林公園步道」或「淡水情歌社區步道」。
        """
        # 1. 優先精確檢查使用者是否落在大型封閉場域多邊形內
        if hasattr(self, "area_rtree") and self.area_rtree.grid:
            for item in self.area_rtree.intersection((lon, lat, lon, lat), objects=True):
                a = item.object
                geom = a.get("geometry", [])
                if len(geom) >= 3 and is_point_in_polygon(lat, lon, geom):
                    a_name = a.get("name", "")
                    a_type = a.get("area_type", "")
                    if a_type == "campus":
                        return f"{a_name}校園步道" if a_name else "校園步道"
                    elif a_type == "park":
                        return f"{a_name}步道" if a_name else "公園步道"
                    elif a_type == "residential":
                        return f"{a_name}社區步道" if a_name else "社區步道"
                    elif a_type == "hospital":
                        return f"{a_name}院區通道" if a_name else "院區通道"

        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        r_deg_lon = radius_m / (111139.0 * cos_lat)
        r_deg_lat = radius_m / 111139.0
        bounds = (lon - r_deg_lon, lat - r_deg_lat, lon + r_deg_lon, lat + r_deg_lat)

        # 2. 檢視鄰近建築物名稱 (淡大驚聲大樓、圖書館、活動中心等)
        for item in self.building_rtree.intersection(bounds, objects=True):
            b = item.object
            b_name = b.get("name", "")
            if any(k in b_name for k in ["大學", "學院", "校區", "大樓", "紀念館", "活動中心", "展示廳", "黑天鵝", "工學館", "商管", "學生活動", "游泳館"]):
                if "淡江" in b_name or "淡大" in b_name:
                    return "淡大校園步道"
                return "校園步道"
            if "公園" in b_name:
                return "公園步道"

        # 3. 檢視鄰近 POI 設施標籤
        for item in self.poi_rtree.intersection(bounds, objects=True):
            p = item.object
            p_name = getattr(p, "name", "")
            p_tags = getattr(p, "tags", {})
            if "淡江" in p_name or "淡大" in p_name:
                return "淡大校園步道"
            if p_tags.get("amenity") in ["university", "college", "school"]:
                return "校園步道"
            if p_tags.get("leisure") in ["park", "garden"] or "公園" in p_name:
                return "公園步道"

        return None

    def get_spatial_context(self, lat: float, lon: float, search_radius_m: float = 120.0) -> Dict[str, Any]:
        """
        【三層分層空間場域判定引擎 (Spatial Hierarchy Containment & Grounding Engine)】
        
        國中生白話解釋：
        視障朋友走在路上或進到建築物時，系統像一位貼心導盲志工，清楚回答：
        「我現在是在哪棟大樓？哪個大學校園？哪座公園？還是哪個社區聚落內？」
        
        四層分級判定邏輯：
        Layer 1 (實體建築多邊形)：精確判定是否身處大樓輪廓內部 (Ray Casting Point-in-Polygon)
        Layer 2 (大型封閉場域)：判定是否身處大學校園、森林公園、醫療院區或住宅社區多邊形內
        Layer 3 (台灣特有門牌與聚落錨定)：結合鄰近門牌點（如淡金路二段121號）與社區名稱（淡水情歌）進行空間錨定
        Layer 4 (室外道路回退)：若在正常街道或人行道上，維持原有道路名稱與門牌區間播報，完全不受干擾
        """
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        r_deg_lon = search_radius_m / (111139.0 * cos_lat)
        r_deg_lat = search_radius_m / 111139.0
        bounds = (lon - r_deg_lon, lat - r_deg_lat, lon + r_deg_lon, lat + r_deg_lat)

        # ----------------------------------------------------
        # Layer 1: 實體建築物多邊形判定 (Physical Building Polygon)
        # ----------------------------------------------------
        found_building = None
        if hasattr(self, "building_rtree") and self.building_rtree.grid:
            for item in self.building_rtree.intersection(bounds, objects=True):
                b = item.object
                geom = b.get("geometry", [])
                if len(geom) >= 3:
                    if is_point_in_polygon(lat, lon, geom):
                        b_name = b.get("name", "")
                        tags = b.get("tags", {})
                        if not b_name or b_name in ("建築物", "無名大樓", "yes"):
                            b_name = tags.get("name") or tags.get("name:zh") or tags.get("description") or ""
                            if not b_name:
                                street = tags.get("addr:street") or ""
                                hn = tags.get("addr:housenumber") or ""
                                if street and hn:
                                    b_name = f"{street}{hn}號 (大樓)"
                                elif hn:
                                    b_name = f"{hn}號 (大樓)"
                                else:
                                    b_name = "建築物"
                        found_building = {
                            "id": b.get("id"),
                            "name": b_name,
                            "building_type": b.get("building_type", "yes"),
                            "levels": b.get("levels", tags.get("building:levels", "")),
                            "height": b.get("height", tags.get("height", "")),
                            "center_lat": b.get("center_lat", lat),
                            "center_lon": b.get("center_lon", lon),
                            "geometry": geom,
                            "tags": tags
                        }
                        break

        # ----------------------------------------------------
        # Layer 2: 大型封閉場域判定 (Campus, Park, Hospital, Residential Complex)
        # ----------------------------------------------------
        found_area = None
        matched_areas = []
        if hasattr(self, "area_rtree") and self.area_rtree.grid:
            # 點包含查詢快篩外接矩形
            for item in self.area_rtree.intersection((lon, lat, lon, lat), objects=True):
                area = item.object
                geom = area.get("geometry", [])
                if len(geom) >= 3 and is_point_in_polygon(lat, lon, geom):
                    matched_areas.append(area)

        if matched_areas:
            priority_map = {
                "campus": 1,
                "hospital": 1,
                "park": 2,
                "sports": 2,
                "residential": 3,
                "commercial": 4
            }
            def area_sort_key(a):
                prio = priority_map.get(a.get("area_type"), 9)
                geom = a.get("geometry", [])
                min_lat = min(p[0] for p in geom)
                max_lat = max(p[0] for p in geom)
                min_lon = min(p[1] for p in geom)
                max_lon = max(p[1] for p in geom)
                approx_area = (max_lat - min_lat) * (max_lon - min_lon)
                return (prio, approx_area)

            matched_areas.sort(key=area_sort_key)
            found_area = matched_areas[0]

        # ----------------------------------------------------
        # Layer 3: 尋找鄰近 35 米內超近門牌點 (Nearest House Number Grounding)
        # ----------------------------------------------------
        nearest_hn = None
        min_hn_dist = 999.0
        if hasattr(self, "house_number_rtree") and self.house_number_rtree.grid:
            hn_r_deg_lon = 35.0 / (111139.0 * cos_lat)
            hn_r_deg_lat = 35.0 / 111139.0
            hn_bounds = (lon - hn_r_deg_lon, lat - hn_r_deg_lat, lon + hn_r_deg_lon, lat + hn_r_deg_lat)
            for item in self.house_number_rtree.intersection(hn_bounds, objects=True):
                hn_obj = item.object
                d = haversine_distance(lat, lon, hn_obj["lat"], hn_obj["lon"])
                if d < min_hn_dist:
                    min_hn_dist = d
                    nearest_hn = hn_obj

        door_anchor = ""
        if nearest_hn and min_hn_dist <= 32.0:
            st = nearest_hn.get("street", "")
            hn = nearest_hn.get("housenumber", "")
            if st and hn:
                door_anchor = f"{st}{hn}號" if not str(hn).endswith("號") else f"{st}{hn}"
            elif hn:
                door_anchor = f"{hn}號" if not str(hn).endswith("號") else hn

        # ----------------------------------------------------
        # Layer 4: 階層決策與結構化組裝 (Hierarchical Decision)
        # ----------------------------------------------------
        # 情況 A：使用者身處實體建築物多邊形內部
        if found_building:
            b_name = found_building["name"]
            parent_name = found_area.get("name") if found_area else ""
            if parent_name and parent_name not in b_name:
                sub_type = found_area.get("sub_type", "園區")
                full_label = f"在【{parent_name} {sub_type}】的【{b_name}】內"
            else:
                full_label = f"在【{b_name}】內"

            return {
                "is_inside": True,
                "context_type": "building",
                "name": b_name,
                "full_label": full_label,
                "building": found_building,
                "area": found_area,
                "door_anchor": door_anchor,
                "id": found_building.get("id"),
                "levels": found_building.get("levels", "")
            }

        # 情況 B：使用者身處封閉場域（校園、公園、醫院、社區聚落）
        if found_area:
            area_type = found_area.get("area_type", "residential")
            area_name = found_area.get("name", "園區")
            sub_type = found_area.get("sub_type", "")

            if area_type == "residential":
                disp_name = f"{area_name} {sub_type}".strip() if sub_type and not area_name.endswith(sub_type) else area_name
                if door_anchor and door_anchor not in disp_name:
                    full_label = f"在【{disp_name}】({door_anchor}) 內"
                else:
                    full_label = f"在【{disp_name}】內"
                
                return {
                    "is_inside": True,
                    "context_type": "residential",
                    "name": disp_name,
                    "full_label": full_label,
                    "building": None,
                    "area": found_area,
                    "door_anchor": door_anchor,
                    "id": found_area.get("id")
                }

            elif area_type == "campus":
                disp_name = f"{area_name} {sub_type}".strip() if sub_type and not area_name.endswith(sub_type) else area_name
                full_label = f"在【{disp_name}】內"
                return {
                    "is_inside": True,
                    "context_type": "campus",
                    "name": disp_name,
                    "full_label": full_label,
                    "building": None,
                    "area": found_area,
                    "door_anchor": door_anchor,
                    "id": found_area.get("id")
                }

            elif area_type == "park":
                full_label = f"在【{area_name}】內"
                return {
                    "is_inside": True,
                    "context_type": "park",
                    "name": area_name,
                    "full_label": full_label,
                    "building": None,
                    "area": found_area,
                    "door_anchor": door_anchor,
                    "id": found_area.get("id")
                }

            elif area_type == "hospital":
                disp_name = f"{area_name} {sub_type}".strip() if sub_type and not area_name.endswith(sub_type) else area_name
                full_label = f"在【{disp_name}】內"
                return {
                    "is_inside": True,
                    "context_type": "hospital",
                    "name": disp_name,
                    "full_label": full_label,
                    "building": None,
                    "area": found_area,
                    "door_anchor": door_anchor,
                    "id": found_area.get("id")
                }

            else:
                full_label = f"在【{area_name}】內"
                return {
                    "is_inside": True,
                    "context_type": area_type,
                    "name": area_name,
                    "full_label": full_label,
                    "building": None,
                    "area": found_area,
                    "door_anchor": door_anchor,
                    "id": found_area.get("id")
                }

        # 情況 C：室外道路、騎樓、人行道 (Outdoor Street / Sidewalk / Arcade)
        return {
            "is_inside": False,
            "context_type": "outdoor",
            "name": "",
            "full_label": "",
            "building": None,
            "area": None,
            "door_anchor": door_anchor,
            "id": None
        }

    def get_containing_building(self, lat: float, lon: float, search_radius_m: float = 120.0) -> Optional[Dict[str, Any]]:
        """
        【取得當前所在建築物或場域（向後相容介面）】
        作用：調用 get_spatial_context，若身處實體大樓或封閉場域，包裝為建築物結構回傳；
        若身處室外道路/人行道，回傳 None。
        """
        ctx = self.get_spatial_context(lat, lon, search_radius_m=search_radius_m)
        if ctx.get("is_inside"):
            bldg = ctx.get("building")
            area = ctx.get("area")
            b_id = ctx.get("id") or (bldg.get("id") if bldg else None) or (area.get("id") if area else None)
            c_lat = (bldg or {}).get("center_lat") or (area or {}).get("center_lat") or lat
            c_lon = (bldg or {}).get("center_lon") or (area or {}).get("center_lon") or lon
            return {
                "id": b_id,
                "name": ctx.get("name", "建築物"),
                "full_label": ctx.get("full_label", ""),
                "building_type": ctx.get("context_type", "building"),
                "levels": (bldg or {}).get("levels", ""),
                "height": (bldg or {}).get("height", ""),
                "center_lat": c_lat,
                "center_lon": c_lon,
                "context_type": ctx.get("context_type", "building"),
                "parent_area": (area.get("name") if area else None)
            }

        return None

    def get_road_info(self, lat: float, lon: float, heading_deg: float) -> Dict[str, Any]:
        """
        【分析當前腳下道路屬性（路名、車道數、單行道、人行道狀況、地面鋪面）】
        """

        # 傳入 heading_deg 與同名道路慣性名稱，啟用「防小巷側吸」與「行進慣性維持」
        current_name = getattr(self, "last_road_name", "")
        road, dist_m = self.find_nearest_road(lat, lon, user_heading=heading_deg, current_road_name=current_name)
        if road and road.get("name"):
            self.last_road_name = road.get("name", "")
        if not road:
            return {
                "street_name": "未知道路",
                "distance_to_road_m": round(dist_m, 1),
                "highway_type": "footway",
                "sidewalk": "none",
                "sidewalk_desc": "無劃設人行道（請靠邊小心通行）",
                "lanes": "1",
                "oneway": "雙向道",
                "surface": "未知路面"
            }

        sidewalk_map = {
            "both": "兩側皆有人行道",
            "left": "左側有人行道",
            "right": "右側有人行道",
            "none": "無劃設人行道（請靠邊小心通行）",
            "separate": "人行道獨立於車道外"
        }
        raw_sw = road.get("sidewalk", "none")
        sw_desc = sidewalk_map.get(raw_sw, f"人行道標示：{raw_sw}")

        raw_name = road.get("name", "人行步道")
        # 若道路名為步道、通道或無名，嘗試進行校園/公園場域自然加權識別
        if raw_name in ["人行步道", "人行小徑", "無名路", "未命名道路", "內部通路", "1F", "巷弄通道"] or re.match(r'^(?:level\s*)?[Bb\d]+[Ff樓層]?$', str(raw_name).strip(), re.IGNORECASE):
            ctx_name = self._detect_campus_or_park_context(lat, lon)
            if ctx_name:
                street_name = ctx_name
            else:
                street_name = "人行步道" if road.get("highway_type") in ["footway", "pedestrian", "path"] else "無名巷弄"
        else:
            street_name = raw_name

        return {
            "street_name": street_name,
            "distance_to_road_m": round(dist_m, 1),
            "highway_type": road.get("highway_type", "residential"),
            "sidewalk": raw_sw,
            "sidewalk_desc": sw_desc,
            "lanes": road.get("lanes", "1"),
            "oneway": "單行道" if road.get("oneway") == "yes" else "雙向道",
            "surface": road.get("surface", "柏油路面")
        }

    def get_nearby_buildings(self, lat: float, lon: float, heading_deg: float, radius_m: float = 50.0) -> List[Dict[str, Any]]:
        """
        【查詢周遭建築物、樓層與距離】
        """
        results = []
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        radius_deg_lon = radius_m / (111139.0 * cos_lat)
        radius_deg_lat = radius_m / 111139.0
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)
        for item in self.building_rtree.intersection(bounds, objects=True):
            b = item.object
            c_lat = b["center_lat"]
            c_lon = b["center_lon"]
            dist = haversine_distance(lat, lon, c_lat, c_lon)
            if dist <= radius_m:
                t_brng = calculate_bearing(lat, lon, c_lat, c_lon)
                rel_brng = relative_bearing(heading_deg, t_brng)
                clock = bearing_to_clock_position(rel_brng)
                rel_dir = bearing_to_relative_direction(rel_brng)

                results.append({
                    "id": b["id"],
                    "name": b["name"],
                    "building_type": b["building_type"],
                    "distance_m": round(dist, 1),
                    "clock_position": clock,
                    "relative_direction": rel_dir,
                    "height": b.get("height", ""),
                    "levels": b.get("levels", "")
                })

        results.sort(key=lambda x: x["distance_m"])
        return results

    def get_nearby_crossings(self, lat: float, lon: float, heading_deg: float, radius_m: float = 50.0) -> List[Dict[str, Any]]:
        """
        【查詢周遭行人斑馬線與導盲磚標記】
        """
        results = []
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        radius_deg_lon = radius_m / (111139.0 * cos_lat)
        radius_deg_lat = radius_m / 111139.0
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)
        for item in self.crossing_rtree.intersection(bounds, objects=True):
            c = item.object
            dist = haversine_distance(lat, lon, c["lat"], c["lon"])
            if dist <= radius_m:
                t_brng = calculate_bearing(lat, lon, c["lat"], c["lon"])
                rel_brng = relative_bearing(heading_deg, t_brng)
                clock = bearing_to_clock_position(rel_brng)
                rel_dir = bearing_to_relative_direction(rel_brng)

                results.append({
                    "id": c["id"],
                    "lat": c["lat"],
                    "lon": c["lon"],
                    "tactile_paving": c.get("tags", {}).get("tactile_paving", "no"),
                    "distance_m": round(dist, 1),
                    "clock_position": clock,
                    "relative_direction": rel_dir
                })

        results.sort(key=lambda x: x["distance_m"])
        return results

    def get_nearby_barriers(self, lat: float, lon: float, heading_deg: float, radius_m: float = 30.0) -> List[Dict[str, Any]]:
        """
        【查詢周遭車擋柱、柵欄與閘門】
        作用：偵測人行道、公園、廣場入口處的各類車擋柱與路障，提供距離與鐘點方位。
        """
        results = []
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        r_lon = radius_m / (111139.0 * cos_lat)
        r_lat = radius_m / 111139.0
        bounds = (lon - r_lon, lat - r_lat, lon + r_lon, lat + r_lat)

        for item in self.barrier_rtree.intersection(bounds, objects=True):
            b = item.object
            b_lat, b_lon = b["lat"], b["lon"]
            dist = haversine_distance(lat, lon, b_lat, b_lon)
            if dist <= radius_m:
                t_brng = calculate_bearing(lat, lon, b_lat, b_lon)
                rel_brng = relative_bearing(heading_deg, t_brng)
                clock = bearing_to_clock_position(rel_brng)
                rel_dir = bearing_to_relative_direction(rel_brng)

                b_name = b.get("name") or "路障"
                results.append({
                    "id": b.get("id"),
                    "name": b_name,
                    "barrier_type": b.get("barrier_type", ""),
                    "access": b.get("access", ""),
                    "wheelchair": b.get("wheelchair", ""),
                    "lat": b_lat,
                    "lon": b_lon,
                    "distance_m": round(dist, 1),
                    "clock_position": clock,
                    "relative_direction": rel_dir,
                    "speech_prompt": f"{rel_dir} {clock} {round(dist)}米：【{b_name}】"
                })

        results.sort(key=lambda x: x["distance_m"])
        return results

    def get_nearby_entrances(self, lat: float, lon: float, heading_deg: float, radius_m: float = 30.0) -> List[Dict[str, Any]]:
        """
        【查詢周遭大樓與店家真實大門出入口】
        作用：指引視障者直接找到實體門口（正門、無障礙入口、側門），消除在建築物外牆徘徊摸索的痛點。
        """
        results = []
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        r_lon = radius_m / (111139.0 * cos_lat)
        r_lat = radius_m / 111139.0
        bounds = (lon - r_lon, lat - r_lat, lon + r_lon, lat + r_lat)

        for item in self.entrance_rtree.intersection(bounds, objects=True):
            e = item.object
            e_lat, e_lon = e["lat"], e["lon"]
            dist = haversine_distance(lat, lon, e_lat, e_lon)
            if dist <= radius_m:
                t_brng = calculate_bearing(lat, lon, e_lat, e_lon)
                rel_brng = relative_bearing(heading_deg, t_brng)
                clock = bearing_to_clock_position(rel_brng)
                rel_dir = bearing_to_relative_direction(rel_brng)

                e_name = e.get("name") or "建築出入口"
                door_type = e.get("door", "")
                wheelchair = e.get("wheelchair", "")
                detail_note = ""
                if wheelchair in ("yes", "designated"):
                    detail_note += " (無障礙入口)"
                if door_type in ("automatic", "sliding"):
                    detail_note += " 自動門"

                results.append({
                    "id": e.get("id"),
                    "name": f"{e_name}{detail_note}".strip(),
                    "entrance_type": e.get("entrance_type", "yes"),
                    "door": door_type,
                    "wheelchair": wheelchair,
                    "lat": e_lat,
                    "lon": e_lon,
                    "distance_m": round(dist, 1),
                    "clock_position": clock,
                    "relative_direction": rel_dir,
                    "speech_prompt": f"{rel_dir} {clock} {round(dist)}米：【{e_name}{detail_note}】"
                })

        results.sort(key=lambda x: x["distance_m"])
        return results

    def get_nearby_steps(self, lat: float, lon: float, heading_deg: float, radius_m: float = 40.0) -> List[Dict[str, Any]]:
        """
        【查詢周遭行人階梯、階數與扶手資訊】
        作用：提前告知即將面對的樓梯、階數多寡、是否有斜坡或扶手，讓視障者做好白杖與腳步心理準備。
        """
        results = []
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        r_lon = radius_m / (111139.0 * cos_lat)
        r_lat = radius_m / 111139.0
        bounds = (lon - r_lon, lat - r_lat, lon + r_lon, lat + r_lat)

        for item in self.steps_rtree.intersection(bounds, objects=True):
            st = item.object
            c_lat = st.get("center_lat") or (st["geometry"][0][0] if st.get("geometry") else lat)
            c_lon = st.get("center_lon") or (st["geometry"][0][1] if st.get("geometry") else lon)
            dist = haversine_distance(lat, lon, c_lat, c_lon)
            if dist <= radius_m:
                t_brng = calculate_bearing(lat, lon, c_lat, c_lon)
                rel_brng = relative_bearing(heading_deg, t_brng)
                clock = bearing_to_clock_position(rel_brng)
                rel_dir = bearing_to_relative_direction(rel_brng)

                st_name = st.get("name") or "人行階梯"
                step_cnt = st.get("step_count", "")
                handrail = st.get("handrail", "")
                ramp = st.get("ramp", "")

                features = []
                if step_cnt:
                    features.append(f"共{step_cnt}階")
                if handrail == "yes":
                    features.append("有扶手")
                elif handrail == "no":
                    features.append("無扶手")
                if ramp in ("yes", "separate"):
                    features.append("附設斜坡")

                feature_str = f" ({'、'.join(features)})" if features else ""

                results.append({
                    "id": st.get("id"),
                    "name": f"{st_name}{feature_str}",
                    "step_count": step_cnt,
                    "handrail": handrail,
                    "ramp": ramp,
                    "surface": st.get("surface", ""),
                    "tactile_paving": st.get("tactile_paving", "unknown"),
                    "lat": c_lat,
                    "lon": c_lon,
                    "distance_m": round(dist, 1),
                    "clock_position": clock,
                    "relative_direction": rel_dir,
                    "speech_prompt": f"{rel_dir} {clock} {round(dist)}米：【{st_name}{feature_str}】"
                })

        results.sort(key=lambda x: x["distance_m"])
        return results

    def get_nearby_micro_amenities(self, lat: float, lon: float, heading_deg: float, radius_m: float = 50.0) -> List[Dict[str, Any]]:
        """
        【查詢周遭公眾微型設施（飲水機、長椅、公廁、郵筒、涼亭）】
        作用：精準標註公園或路側最貼近民生需求的休憩設施，即使 OSM 未標註店名亦能完整掌握。
        """
        results = []
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        r_lon = radius_m / (111139.0 * cos_lat)
        r_lat = radius_m / 111139.0
        bounds = (lon - r_lon, lat - r_lat, lon + r_lon, lat + r_lat)

        for item in self.micro_amenity_rtree.intersection(bounds, objects=True):
            ma = item.object
            ma_lat, ma_lon = ma["lat"], ma["lon"]
            dist = haversine_distance(lat, lon, ma_lat, ma_lon)
            if dist <= radius_m:
                t_brng = calculate_bearing(lat, lon, ma_lat, ma_lon)
                rel_brng = relative_bearing(heading_deg, t_brng)
                clock = bearing_to_clock_position(rel_brng)
                rel_dir = bearing_to_relative_direction(rel_brng)

                ma_name = ma.get("name") or "公眾設施"
                results.append({
                    "id": ma.get("id"),
                    "name": ma_name,
                    "amenity_type": ma.get("amenity_type", ""),
                    "wheelchair": ma.get("wheelchair", ""),
                    "fee": ma.get("fee", ""),
                    "lat": ma_lat,
                    "lon": ma_lon,
                    "distance_m": round(dist, 1),
                    "clock_position": clock,
                    "relative_direction": rel_dir,
                    "speech_prompt": f"{rel_dir} {clock} {round(dist)}米：【{ma_name}】"
                })

        results.sort(key=lambda x: x["distance_m"])
        return results

    def get_left_right_side_scan(self, lat: float, lon: float, heading_deg: float, radius_m: float = 60.0) -> Dict[str, Any]:
        """
        【左右兩側門牌號碼與相鄰巷弄掃描】
        作用：依據道路法向量與使用者朝向，精準區分道路實體左側與右側的門牌與巷弄。
        """
        left_numbers = []
        right_numbers = []
        left_alleys = []
        right_alleys = []

        # 1. 尋找最近道路與道路方向向量 (用於穩定左右側劃分)
        nearest_road, _ = self.find_nearest_road(lat, lon)
        road_seg = None
        if nearest_road and nearest_road.get("geometry") and len(nearest_road["geometry"]) >= 2:
            geom = nearest_road["geometry"]
            # 找出距離目前位置最近的線段
            best_d = 999.0
            for i in range(len(geom) - 1):
                p1, p2 = geom[i], geom[i+1]
                mid_lat = (p1[0] + p2[0]) / 2.0
                mid_lon = (p1[1] + p2[1]) / 2.0
                d = haversine_distance(lat, lon, mid_lat, mid_lon)
                if d < best_d:
                    best_d = d
                    # 確保線段向量與使用者前進方向同向
                    seg_bearing = calculate_bearing(p1[0], p1[1], p2[0], p2[1])
                    if abs(relative_bearing(heading_deg, seg_bearing)) > 90:
                        road_seg = (p2, p1)
                    else:
                        road_seg = (p1, p2)

        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        radius_deg_lon = radius_m / (111139.0 * cos_lat)
        radius_deg_lat = radius_m / 111139.0
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)
        for item in self.house_number_rtree.intersection(bounds, objects=True):
            h = item.object
            dist = haversine_distance(lat, lon, h["lat"], h["lon"])
            if dist <= radius_m:
                brng = calculate_bearing(lat, lon, h["lat"], h["lon"])
                rel_b = relative_bearing(heading_deg, brng)
                clock = bearing_to_clock_position(rel_b)
                rel_dir = bearing_to_relative_direction(rel_b)
                h_num = h["housenumber"]

                item = {
                    "number": str(h_num).strip().rstrip("號"),
                    "name": h.get("name", ""),
                    "street": h.get("street", ""),
                    "distance_m": round(dist, 1),
                    "clock": clock,
                    "relative_direction": rel_dir
                }

                # 優先使用道路法向量外積判斷左右，抗手機朝向震盪
                if road_seg:
                    p1, p2 = road_seg
                    dx = p2[1] - p1[1]
                    dy = p2[0] - p1[0]
                    cp = dx * (h["lat"] - p1[0]) - dy * (h["lon"] - p1[1])
                    is_left = (cp > 0)
                else:
                    is_left = (rel_b < 0)

                if is_left:
                    left_numbers.append(item)
                else:
                    right_numbers.append(item)

        left_numbers.sort(key=lambda x: x["distance_m"])
        right_numbers.sort(key=lambda x: x["distance_m"])

        for r in self.roads:
            name = r.get("name", "")
            if "巷" in name or "弄" in name:
                geom = r.get("geometry", [])
                if geom:
                    min_d = min(haversine_distance(lat, lon, pt[0], pt[1]) for pt in geom)
                    if min_d <= radius_m:
                        pt = min(geom, key=lambda p: haversine_distance(lat, lon, p[0], p[1]))
                        brng = calculate_bearing(lat, lon, pt[0], pt[1])
                        rel_b = relative_bearing(heading_deg, brng)
                        rel_dir = bearing_to_relative_direction(rel_b)
                        alley_item = {
                            "name": name,
                            "distance_m": round(min_d, 1),
                            "relative_direction": rel_dir
                        }
                        if rel_b < 0 and not any(a["name"] == name for a in left_alleys):
                            left_alleys.append(alley_item)
                        elif rel_b >= 0 and not any(a["name"] == name for a in right_alleys):
                            right_alleys.append(alley_item)

        # 格式化輸出並去除重複門牌 (去重並附帶實體建築/店家名稱)
        def format_side_hn(candidates):
            seen_numbers = set()
            result = []
            for x in candidates:
                num_clean = str(x['number']).strip().rstrip("號")
                if not num_clean or num_clean in seen_numbers:
                    continue
                seen_numbers.add(num_clean)
                hn = f"{num_clean}號"
                if x.get("name"):
                    result.append(f"{hn} ({x['name']})")
                else:
                    result.append(hn)
                if len(result) >= 4:
                    break
            return result

        left_nums_str = format_side_hn(left_numbers)
        right_nums_str = format_side_hn(right_numbers)

        return {
            "left_side": {
                "house_numbers": left_nums_str,
                "alleys": left_alleys[:3]
            },
            "right_side": {
                "house_numbers": right_nums_str,
                "alleys": right_alleys[:3]
            }
        }

    def get_interpolated_door_numbers(self, lat: float, lon: float, heading_deg: float) -> Dict[str, str]:
        """
        【真實門牌仲裁與線上動態補全 (方案 A + 方案 C)】
        作用：
        1. 【方案 A 本地真實門牌】：優先檢索周遭 45 米內本地真實門牌（含建物、店家登記門牌），依道路法向量區分左右側最近門牌。
        2. 【方案 C 線上動態補全】：若本地無門牌，自動觸發線上高精度反查 (ArcGIS/NLSC) 並寫入持久快取，實現永久離線。
        3. 【零猜測原則】：徹底移除數學內插估算，未獲取真實門牌前不臆測假號碼。
        """
        # 1. 取得當前道路資訊以進行同街比對
        curr_road_info = self.get_road_info(lat, lon, heading_deg)
        curr_street = curr_road_info.get("street_name", "")

        # 2. 尋找最近道路幾何向量以穩定劃分左右側
        nearest_road, _ = self.find_nearest_road(lat, lon)
        road_seg = None
        if nearest_road and nearest_road.get("geometry") and len(nearest_road["geometry"]) >= 2:
            geom = nearest_road["geometry"]
            best_d = 999.0
            for i in range(len(geom) - 1):
                p1, p2 = geom[i], geom[i+1]
                mid_lat = (p1[0] + p2[0]) / 2.0
                mid_lon = (p1[1] + p2[1]) / 2.0
                d = haversine_distance(lat, lon, mid_lat, mid_lon)
                if d < best_d:
                    best_d = d
                    seg_bearing = calculate_bearing(p1[0], p1[1], p2[0], p2[1])
                    rel_angle = abs(relative_bearing(heading_deg, seg_bearing))

                    # 遲滯鎖定機制 (Hysteresis Direction Latch)：
                    # 防止手持擺動或手機放入口袋時航向在 90° 垂直死角微小抖動，
                    # 導致道路幾何向量瞬間 180° 反轉，引發左右兩側門牌乒乓跳動！
                    # 具備 90° 寬幅遲滯緩衝區 (45° ~ 135°)：只有轉向偏角 > 135° (確切掉頭反向) 才判定為反向，轉回 < 45° (確切正向前進) 才判定為順向。
                    # 徹底杜絕視障者執白手杖行走時 60° 手臂自然擺動穿透遲滯區造成的門牌左右顛倒！
                    latch_key = f"{curr_street}:{round(p1[0], 4)}_{round(p1[1], 4)}"
                    if not hasattr(self, "_road_seg_latch"):
                        self._road_seg_latch = {}

                    is_reversed = self._road_seg_latch.get(latch_key, None)
                    if is_reversed is None:
                        is_reversed = (rel_angle > 90)
                    else:
                        if is_reversed and rel_angle < 45:
                            is_reversed = False
                        elif not is_reversed and rel_angle > 135:
                            is_reversed = True

                    self._road_seg_latch[latch_key] = is_reversed
                    if is_reversed:
                        road_seg = (p2, p1)
                    else:
                        road_seg = (p1, p2)

        # 3. 【方案 A】：從門牌空間索引中檢索周圍 45 公尺內的實體門牌
        radius_m = 45.0
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        radius_deg_lon = radius_m / (111139.0 * cos_lat)
        radius_deg_lat = radius_m / 111139.0
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)

        left_candidates = []
        right_candidates = []

        for item in self.house_number_rtree.intersection(bounds, objects=True):
            h = item.object
            d = haversine_distance(lat, lon, h["lat"], h["lon"])
            if d > radius_m:
                continue

            h_street = h.get("street", "")
            # 優先過濾屬於當前道路的門牌（若無街道標籤，限距離 <= 18m 之鄰近點）
            if curr_street and curr_street not in ["無名路", "未命名道路"]:
                if h_street and curr_street not in h_street and h_street not in curr_street:
                    continue
                if not h_street and d > 18.0:
                    continue

            brng = calculate_bearing(lat, lon, h["lat"], h["lon"])
            rel_b = relative_bearing(heading_deg, brng)

            # 依道路幾何法向量外積判斷左右
            if road_seg:
                p1, p2 = road_seg
                dx = p2[1] - p1[1]
                dy = p2[0] - p1[0]
                cp = dx * (h["lat"] - p1[0]) - dy * (h["lon"] - p1[1])
                is_left = (cp > 0)
            else:
                is_left = (rel_b < 0)

            clean_hn = str(h.get("housenumber", "")).strip().rstrip("號")
            candidate = {
                "number": clean_hn,
                "name": h.get("name", ""),
                "street": h_street,
                "distance_m": d,
                "lat": h["lat"],
                "lon": h["lon"]
            }

            if is_left:
                left_candidates.append(candidate)
            else:
                right_candidates.append(candidate)

        left_candidates.sort(key=lambda x: x["distance_m"])
        right_candidates.sort(key=lambda x: x["distance_m"])

        left_desc = ""
        right_desc = ""
        concise_parts = []

        if left_candidates:
            best_l = left_candidates[0]
            l_num = best_l["number"]
            l_name = f" ({best_l['name']})" if best_l.get("name") else ""
            left_desc = f"門牌 {l_num}號{l_name}"
            concise_parts.append(f"左側 {l_num}號{l_name}")

        if right_candidates:
            best_r = right_candidates[0]
            r_num = best_r["number"]
            r_name = f" ({best_r['name']})" if best_r.get("name") else ""
            right_desc = f"門牌 {r_num}號{r_name}"
            concise_parts.append(f"右側 {r_num}號{r_name}")

        concise_door = "，".join(concise_parts)

        # 4. 【方案 C】：若本地兩側均無門牌，啟動線上官方反向地理編碼備援與持久化快取
        if not left_desc and not right_desc:
            try:
                from nmap.data.cache import CacheManager
                cache = CacheManager()
                cache_key = f"doorplate:{round(lat, 5)}:{round(lon, 5)}"
                cached = cache.get_geocode(cache_key)
                if cached:
                    c_hn = cached.get("housenumber", "")
                    c_name = cached.get("name", "")
                    c_st = cached.get("street", curr_street)
                    name_str = f" ({c_name})" if c_name else ""
                    if c_hn:
                        concise_door = f"門牌 {c_hn}號{name_str} (官方資料)"
                        left_desc = concise_door
                else:
                    # 快取無資料：非同步發起一次線上查詢，存入 nmap_cache.db 供下次瞬間命中
                    def fetch_online_doorplate():
                        try:
                            from nmap.data.geocoders import NominatimClient
                            client = NominatimClient(cache_manager=cache)
                            client.get_doorplate_online(lat, lon)
                        except Exception:
                            pass
                    threading.Thread(target=fetch_online_doorplate, daemon=True).start()
            except Exception:
                pass

        return {
            "left": left_desc,
            "right": right_desc,
            "left_side_estimate": left_desc,
            "right_side_estimate": right_desc,
            "concise_door": concise_door
        }

    def get_intersection_clock_bearings(self, lat: float, lon: float, heading_deg: float, radius_m: float = 35.0) -> List[Dict[str, Any]]:
        """
        【路口各分支道路之 12 小時鐘點方位分析】
        作用：在十字路口或圓環，精確列出各個岔路分支的鐘點方向（例如：「2點鐘方向：北新路一段」）。
        """
        branches = []
        seen_roads = set()

        curr_road_info = self.get_road_info(lat, lon, heading_deg)
        curr_name = curr_road_info.get("street_name", "")

        for road in self.roads:
            name = road.get("name", "未命名道路")
            if not name or name in seen_roads:
                continue

            geom = road.get("geometry", [])
            if len(geom) < 2:
                continue

            # 找出折線上最靠近目前位置的頂點
            min_d = min(haversine_distance(lat, lon, pt[0], pt[1]) for pt in geom)
            if min_d <= radius_m:
                closest_pt = min(geom, key=lambda pt: haversine_distance(lat, lon, pt[0], pt[1]))
                t_brng = calculate_bearing(lat, lon, closest_pt[0], closest_pt[1])
                rel_b = relative_bearing(heading_deg, t_brng)
                clock_pos = bearing_to_clock_position(rel_b)
                rel_dir = bearing_to_relative_direction(rel_b)

                seen_roads.add(name)
                branches.append({
                    "road_name": name,
                    "distance_m": round(min_d, 1),
                    "bearing": t_brng,
                    "clock_position": clock_pos,
                    "relative_direction": rel_dir,
                    "highway_type": road.get("highway_type", "road")
                })

        branches.sort(key=lambda x: x["distance_m"])
        return branches


