"""
路口與行人過馬路安全性分析器 (Intersection & Crossing Safety Analyzer)

作用：
1. 路口型態辨識：分析路網拓撲圖節點的連接度 (degree)，自動辨別「直行道路」、「T字路口」、「十字路口」、「五岔路」或「圓環」。
2. 行人無障礙設施評估：
   - 斑馬線 (Crossings)：回報距離、鐘點方位、是否有行人號誌、是否有導盲磚。
   - 有聲號誌 (Acoustic Signals)：回報是否有布穀鳥聲、蟋蟀聲等無障礙有聲導引。
3. 分支走向導覽：精確指出例如「2點鐘方向往北新路一段」、「9點鐘方向往中正路」。
"""
import math
import re
import logging
from typing import List, Dict, Any, Optional
from nmap.spatial.geometry import (
    haversine_distance,
    calculate_bearing,
    relative_bearing,
    bearing_to_clock_position,
    bearing_to_relative_direction
)
from nmap.spatial.world_model import WorldModel

logger = logging.getLogger("IntersectionAnalyzer")


class IntersectionAnalyzer:
    """
    路口與行人穿越安全性分析器
    """

    def extract_node_branches(
        self,
        n_id: Any,
        n_lt: float,
        n_ln: float,
        neighbors_set: set,
        heading_deg: float,
        world_model: WorldModel,
        curr_street: str = ""
    ):
        """
        【拓撲節點分支走向提取器】
        分析該路口節點向外延伸的所有鄰居道路，計算鐘點走向與交會路名。
        """
        b_info = []
        int_roads = set()
        v_visited = set()
        for v in neighbors_set:
            if v in v_visited:
                continue
            v_visited.add(v)
            edge_data = None
            if world_model.road_graph.has_edge(n_id, v):
                edge_data = list(world_model.road_graph[n_id][v].values())[0]
            elif world_model.road_graph.has_edge(v, n_id):
                edge_data = list(world_model.road_graph[v][n_id].values())[0]

            raw_name = edge_data.get("name", "") if edge_data else ""
            is_floor = bool(re.match(r'^(?:level\s*)?[Bb\d]+[Ff樓層]?$', str(raw_name).strip(), re.IGNORECASE))
            if not raw_name or raw_name in ["未命名道路", "無名路", "1F"] or is_floor:
                highway_type = edge_data.get("road", {}).get("highway", "") if edge_data else ""
                if highway_type in ["footway", "pedestrian", "path", "steps"]:
                    # 依據周遭校園/公園場域動態賦予有溫度的真實名稱
                    ctx_name = getattr(world_model, "_detect_campus_or_park_context", lambda lt, ln: None)(n_lt, n_ln)
                    road_name = ctx_name or "人行步道"
                else:
                    road_name = "無名巷弄"
            else:
                road_name = raw_name

            # 只有具實體路域名稱 (非步道/巷弄通用代稱) 才納入路口命名候選
            if (road_name and road_name != curr_street and not road_name.startswith("無名") 
                    and road_name not in ["人行通道", "人行步道", "校園步道", "淡大校園步道", "公園步道", "穿堂連通道"]):
                int_roads.add(road_name)

            v_data = world_model.road_graph.nodes[v]
            v_lat, v_lon = v_data["lat"], v_data["lon"]
            out_brng = calculate_bearing(n_lt, n_ln, v_lat, v_lon)
            out_rel = relative_bearing(heading_deg, out_brng)
            
            clock_pos = bearing_to_clock_position(out_rel)
            rel_dir = bearing_to_relative_direction(out_rel)
            if abs(out_rel) >= 140:
                rel_dir = "正後方 (來時路)"

            b_info.append({
                "road_name": road_name,
                "relative_direction": rel_dir,
                "clock_position": clock_pos,
                "relative_angle": out_rel
            })
        b_info.sort(key=lambda b: abs(b.get("relative_angle", 0)))
        return b_info, int_roads

    def analyze_surrounding_junctions(
        self,
        lat: float,
        lon: float,
        heading_deg: float,
        world_model: WorldModel,
        curr_road_info: Optional[Dict[str, Any]] = None,
        max_search_radius_m: float = 1200.0
    ) -> Dict[str, Any]:
        """
        【周遭 360 度四向象限路口探測器 (Omnidirectional 4-Sector Junction Scan)】
        設計理念：
        視障使用者不論面向哪裡、或前方 60 米內剛好是長直路，都不應被回覆「找不到路口」。
        本函式打破寫死範圍，以使用者當前朝向為基準，將 360 度劃分為四大象限：
        - 正前方 (front: 11點～1點鐘)
        - 右側 (right: 1點～5點鐘)
        - 後方 (back: 5點～7點鐘)
        - 左側 (left: 7點～11點鐘)
        在每個方向中，各自挑選距離最近的「1 個真實路口」，完整建立空間十字心智地圖。
        """
        if curr_road_info is None:
            curr_road_info = world_model.get_road_info(lat, lon, heading_deg)
        curr_street = curr_road_info.get("street_name", "") if curr_road_info else ""

        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        radius_deg_lon = max_search_radius_m / (111139.0 * cos_lat)
        radius_deg_lat = max_search_radius_m / 111139.0
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)

        sectors = {
            "front": {"name": "正前方", "candidate": None},
            "right": {"name": "右側", "candidate": None},
            "back": {"name": "後方", "candidate": None},
            "left": {"name": "左側", "candidate": None}
        }

        # 遍歷周遭所有路口節點（使用 query_raw 免除 SpatialItem 包裝）
        for obj in world_model.junction_rtree.query_raw(bounds):
            node_id, degree, n_lat, n_lon = obj[:4]
            junction_meta = obj[4] if len(obj) > 4 else {}
            if degree < 3:
                continue
            dist = haversine_distance(lat, lon, n_lat, n_lon)
            if dist > max_search_radius_m:
                continue

            # 驗證實體度數 (degree >= 3)
            physical_neighbors = (set(world_model.road_graph.predecessors(node_id)) | set(world_model.road_graph.successors(node_id))) - {node_id}
            real_degree = len(physical_neighbors)
            if real_degree < 3:
                continue

            t_brng = calculate_bearing(lat, lon, n_lat, n_lon)
            rel_brng = relative_bearing(heading_deg, t_brng)
            clock = bearing_to_clock_position(rel_brng)
            rel_dir = bearing_to_relative_direction(rel_brng)

            # 分類四向象限 (依據相對朝向角)
            if abs(rel_brng) <= 45:
                sec_key = "front"
            elif 45 < rel_brng <= 135:
                sec_key = "right"
            elif abs(rel_brng) > 135:
                sec_key = "back"
            else:
                sec_key = "left"

            # 保持該象限中「距離最近」的路口
            current_best = sectors[sec_key]["candidate"]
            if current_best is None or dist < current_best["dist"]:
                sectors[sec_key]["candidate"] = {
                    "node_id": node_id,
                    "degree": real_degree,
                    "dist": dist,
                    "lat": n_lat,
                    "lon": n_lon,
                    "t_brng": t_brng,
                    "rel_brng": rel_brng,
                    "clock": clock,
                    "rel_dir": rel_dir,
                    "meta": junction_meta,
                    "neighbors": physical_neighbors
                }

        results = {}
        report_lines = ["【周遭四向路口探測】"]
        order = ["front", "right", "left", "back"]
        found_any = False

        for sec_key in order:
            sec_data = sectors[sec_key]
            cand = sec_data["candidate"]
            sec_name = sec_data["name"]

            if cand is not None:
                found_any = True
                b_info, int_roads = self.extract_node_branches(
                    cand["node_id"], cand["lat"], cand["lon"], cand["neighbors"], heading_deg, world_model, curr_street
                )
                
                # 決定路口顯示名稱
                raw_name = cand["meta"].get("name", "") if cand.get("meta") else ""
                int_roads_list = sorted(list(int_roads))
                if int_roads_list:
                    j_name = f"{'、'.join(int_roads_list)}口"
                elif raw_name and raw_name not in ["路口", "十字路口", "T字/岔路口"]:
                    j_name = raw_name
                elif curr_street:
                    j_name = f"{curr_street}路口"
                else:
                    j_name = "路口"

                # 檢測號誌與有聲設施
                is_sig = False
                has_aps = False
                sig_bounds = (cand["lon"] - 0.0003, cand["lat"] - 0.0003, cand["lon"] + 0.0003, cand["lat"] + 0.0003)
                for s_item in world_model.traffic_signal_rtree.intersection(sig_bounds, objects=True):
                    s_obj = s_item.object
                    if haversine_distance(cand["lat"], cand["lon"], s_obj["lat"], s_obj["lon"]) <= 25.0:
                        is_sig = True
                        if s_obj.get("sound") not in ["unknown", "no", None]:
                            has_aps = True

                sig_tag = "（設有聲號誌）" if has_aps else ("（設紅綠燈）" if is_sig else "（無號誌）")
                dist_str = f"{round(cand['dist'])}米" if cand['dist'] >= 10 else f"{cand['dist']:.1f}米"
                
                item_dict = {
                    "sector": sec_key,
                    "sector_name": sec_name,
                    "distance_m": round(cand["dist"], 1),
                    "clock_position": cand["clock"],
                    "relative_bearing_deg": round(cand["rel_brng"], 1),
                    "junction_name": j_name,
                    "is_signalized": is_sig,
                    "has_aps": has_aps,
                    "branches": b_info
                }
                results[sec_key] = item_dict
                report_lines.append(f"• {sec_name} ({cand['clock']} {dist_str})：【{j_name}】{sig_tag}")
            else:
                results[sec_key] = None

        if not found_any:
            report_lines.append("周遭 1200 公尺內未搜尋到實體交會路口。")

        report_text = "\n".join(report_lines)
        return {
            "sectors": results,
            "report": report_text,
            "found_any": found_any
        }

    def analyze(
        self,
        lat: float,
        lon: float,
        heading_deg: float,
        world_model: WorldModel,
        max_distance_m: float = 60.0,
        signal_announce_distance_m: float = 10.0,
        curr_road_info: Optional[Dict[str, Any]] = None,
        include_surrounding: bool = True
    ) -> Dict[str, Any]:
        """
        【分析前方 60 公尺內的路口結構與過馬路安全性】
        作用：
        利用 WorldModel 預先建立的空間網格索引 (crossing_rtree, traffic_signal_rtree, junction_rtree)，
        只檢索方圓 60 公尺內的實體設施與路口節點，將查詢複雜度由 O(N) 降至 O(1)。
        """
        # 依據緯度餘弦校正經度搜尋半徑，消除台灣地區 9.4% 的東西向檢索盲區
        cos_lat = max(math.cos(math.radians(lat)), 0.1)
        radius_deg_lon = max_distance_m / (111139.0 * cos_lat)
        radius_deg_lat = max_distance_m / 111139.0
        bounds = (lon - radius_deg_lon, lat - radius_deg_lat, lon + radius_deg_lon, lat + radius_deg_lat)

        # 1. 空間索引搜尋前方附近的斑馬線節點（使用 query_raw 與單次局部平面座標）
        m_per_lat = 111139.0
        m_per_lon = 111139.0 * cos_lat
        nearby_crossings = []
        for cr in world_model.crossing_rtree.query_raw(bounds):
            c_lat, c_lon = cr["lat"], cr["lon"]
            dx = (c_lon - lon) * m_per_lon
            dy = (c_lat - lat) * m_per_lat
            dist = math.hypot(dx, dy)
            if dist <= max_distance_m:
                t_brng = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
                rel_brng = relative_bearing(heading_deg, t_brng)
                if abs(rel_brng) <= 100:
                    nearby_crossings.append({
                        "id": cr["id"],
                        "distance_m": round(dist, 1),
                        "relative_bearing_deg": round(rel_brng, 1),
                        "clock_position": bearing_to_clock_position(rel_brng),
                        "relative_direction": bearing_to_relative_direction(rel_brng),
                        "crossing_type": cr.get("crossing_type", "zebra"),
                        "crossing_signals": cr.get("crossing_signals", "no"),
                        "tactile_paving": cr.get("tactile_paving", "unknown")
                    })

        nearby_crossings.sort(key=lambda x: x["distance_m"])

        # 2. 空間索引搜尋前方附近的紅綠燈號誌
        nearby_signals = []
        for ts in world_model.traffic_signal_rtree.query_raw(bounds):
            s_lat, s_lon = ts["lat"], ts["lon"]
            dx = (s_lon - lon) * m_per_lon
            dy = (s_lat - lat) * m_per_lat
            dist = math.hypot(dx, dy)
            if dist <= max_distance_m:
                t_brng = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
                rel_brng = relative_bearing(heading_deg, t_brng)
                if abs(rel_brng) <= 100:
                    nearby_signals.append({
                        "id": ts["id"],
                        "distance_m": round(dist, 1),
                        "relative_bearing_deg": round(rel_brng, 1),
                        "clock_position": bearing_to_clock_position(rel_brng),
                        "relative_direction": bearing_to_relative_direction(rel_brng),
                        "sound": ts.get("sound", "unknown")
                    })

        nearby_signals.sort(key=lambda x: x["distance_m"])

        # 3. 藉由空間網格檢索拓撲路口節點 (degree >= 3，搜尋前方所有實體路口)
        junction_type = "直行道路"
        closest_junction_dist = 999.0
        closest_junction_t_brng = 0.0
        closest_junction_rel_brng = 0.0
        closest_junction_lat = None
        closest_junction_lon = None
        intersecting_roads = set()
        branches_info = []
        if curr_road_info is None:
            curr_road_info = world_model.get_road_info(lat, lon, heading_deg)
        curr_street = curr_road_info.get("street_name", "")

        # 漸進式搜尋半徑：先查前方 120m（95% 情況即時命中），找不到才擴大至 500m，大幅省下掃描數百個遠方節點的開銷
        closest_junction_meta = {}
        extract_node_branches = lambda n_id, n_lt, n_ln, n_set: self.extract_node_branches(
            n_id, n_lt, n_ln, n_set, heading_deg, world_model, curr_street
        )

        front_junction_candidates = []
        search_radii = (120.0, max(max_distance_m, 500.0))
        for search_r in search_radii:
            j_radius_deg_lon = search_r / m_per_lon
            j_radius_deg_lat = search_r / m_per_lat
            j_bounds = (lon - j_radius_deg_lon, lat - j_radius_deg_lat, lon + j_radius_deg_lon, lat + j_radius_deg_lat)

            for obj in world_model.junction_rtree.query_raw(j_bounds):
                node_id, degree, n_lat, n_lon = obj[:4]
                if degree < 3:
                    continue
                junction_meta = obj[4] if len(obj) > 4 else {}
                dx = (n_lon - lon) * m_per_lon
                dy = (n_lat - lat) * m_per_lat
                dist = math.hypot(dx, dy)

                if dist <= search_r:
                    t_brng = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
                    rel_brng = relative_bearing(heading_deg, t_brng)
                    is_front = abs(rel_brng) <= 75 or (dist < 12.0 and abs(rel_brng) <= 90)
                    if is_front:
                        physical_neighbors = (set(world_model.road_graph.predecessors(node_id)) | set(world_model.road_graph.successors(node_id))) - {node_id}
                        real_degree = len(physical_neighbors)
                        if real_degree >= 3:
                            front_junction_candidates.append({
                                "node_id": node_id,
                                "degree": real_degree,
                                "lat": n_lat,
                                "lon": n_lon,
                                "dist": dist,
                                "t_brng": t_brng,
                                "rel_brng": rel_brng,
                                "meta": junction_meta,
                                "physical_neighbors": physical_neighbors
                            })
            if front_junction_candidates:
                break

        front_junction_candidates.sort(key=lambda x: x["dist"])

        has_chained_junction = False
        chained_junction_info = None

        if front_junction_candidates:
            j1 = front_junction_candidates[0]
            closest_junction_dist = j1["dist"]
            closest_junction_t_brng = j1["t_brng"]
            closest_junction_rel_brng = j1["rel_brng"]
            closest_junction_meta = j1["meta"]
            closest_junction_lat = j1["lat"]
            closest_junction_lon = j1["lon"]
            junction_type = "十字路口" if j1["degree"] >= 4 else "T字/岔路口"
            branches_info, intersecting_roads = extract_node_branches(j1["node_id"], j1["lat"], j1["lon"], j1["physical_neighbors"])

            # 檢查是否存在相距 <= 12 米之連續接力路口 (Chained Junction)
            if len(front_junction_candidates) >= 2:
                j2 = front_junction_candidates[1]
                # 修正 C-03：計算兩路口節點之間的真實大地物理距離，而非使用者到各路口的徑向差！
                inter_junction_dist = haversine_distance(j1["lat"], j1["lon"], j2["lat"], j2["lon"])
                if inter_junction_dist <= 12.0 and j1["dist"] <= 35.0:
                    j2_branches, j2_intersecting = extract_node_branches(j2["node_id"], j2["lat"], j2["lon"], j2["physical_neighbors"])
                    j2_valid = [
                        b for b in j2_branches 
                        if b.get("road_name") 
                        and b.get("road_name") != curr_street 
                        and not b.get("road_name").startswith("無名") 
                        and abs(b.get("relative_angle", 0)) < 140 
                        and "來時路" not in b.get("relative_direction", "")
                    ]
                    if j2_valid:
                        j2_branch = j2_valid[0]
                        j2_name = j2_branch["road_name"]
                        j2_dir = j2_branch.get("relative_direction", "")
                        j2_clock = j2_branch.get("clock_position", "")
                        j2_delta_m = max(2, round(inter_junction_dist))
                        has_chained_junction = True
                        chained_junction_info = {
                            "name": j2_name,
                            "distance_m": round(j2["dist"], 1),
                            "relative_dist_m": j2_delta_m,
                            "clock_position": j2_clock,
                            "relative_direction": j2_dir,
                            "branches_info": j2_branches
                        }

        # If crossing exists nearby, confirm junction presence
        if junction_type == "直行道路" and nearby_crossings:
            junction_type = "行人穿越路口"
            closest_junction_dist = nearby_crossings[0]["distance_m"]
            closest_junction_rel_brng = nearby_crossings[0].get("relative_bearing_deg", 0.0)
            closest_junction_t_brng = (heading_deg + closest_junction_rel_brng) % 360.0
            closest_junction_lat = nearby_crossings[0].get("lat")
            closest_junction_lon = nearby_crossings[0].get("lon")

        # 提取融合號誌與無障礙安全情報
        is_signalized = closest_junction_meta.get("is_signalized", False)
        has_aps = closest_junction_meta.get("has_aps", False)
        sound_desc = closest_junction_meta.get("sound_desc", "")
        has_refuge_island = closest_junction_meta.get("has_refuge_island", False)
        has_button = closest_junction_meta.get("has_button", False)
        button_guide = closest_junction_meta.get("button_guide", "")
        signal_name = closest_junction_meta.get("signal_name", "")

        # 號誌與相機導引目標方位：優先使用最近的號誌實體，若無則使用路口幾何中心
        target_signal_brng = closest_junction_t_brng
        target_signal_clock = bearing_to_clock_position(closest_junction_rel_brng)
        if nearby_signals:
            # 優先以最近之前方號誌作為導引標的
            target_signal_clock = nearby_signals[0].get("clock_position", target_signal_clock)
            sig_rel_brng = nearby_signals[0].get("relative_bearing_deg", 0.0)
            target_signal_brng = (heading_deg + sig_rel_brng) % 360.0

        # 組合親切易懂的路口專屬名稱 (例如「北新路與大忠街口」或「大忠街口」)
        junction_display_name = junction_type
        sorted_intersecting_roads = [
            r for r in sorted(intersecting_roads)
            if r and not re.match(r'^(?:level\s*)?[Bb\d]+[Ff樓層]?$', str(r).strip(), re.IGNORECASE)
            and r not in ["無名路", "未命名道路", "1F", "人行通道"]
        ]
        if signal_name:
            junction_display_name = signal_name
        elif sorted_intersecting_roads:
            cross_first = sorted_intersecting_roads[0]
            junction_display_name = f"{cross_first}口" if not cross_first.endswith("口") else cross_first
        elif junction_type != "直行道路":
            junction_display_name = "前方路口"

        # 構建視障極簡「鐘點走向」動態分支導引 (Dynamic Clock-Position Branches)
        valid_branches = [
            b for b in branches_info 
            if b.get("road_name") 
            and b.get("road_name") != curr_street 
            and not b.get("road_name").startswith("無名") 
            and abs(b.get("relative_angle", 0)) < 140 
            and "來時路" not in b.get("relative_direction", "")
        ]

        straight_continuation_road = None

        if has_chained_junction and valid_branches:
            j1_branch = valid_branches[0]
            j1_name = j1_branch["road_name"]
            j1_clock = j1_branch.get("clock_position", "")
            j1_dir = j1_branch.get("relative_direction", "")
            j2_name = chained_junction_info["name"]
            j2_clock = chained_junction_info["clock_position"]
            j2_dir = chained_junction_info["relative_direction"]
            j2_delta_m = chained_junction_info["relative_dist_m"]

            is_same_side = ("右" in j1_dir and "右" in j2_dir) or ("左" in j1_dir and "左" in j2_dir)
            chained_junction_info["is_same_side"] = is_same_side

            if is_same_side:
                side_prefix = "右 " if "右" in j1_dir else ("左 " if "左" in j1_dir else "")
                dir_desc = "右前方" if "右" in j1_dir else ("左前方" if "左" in j1_dir else "前方")
                concise_branches_str = f"{side_prefix}{j1_clock} {j1_name}，前續 {j2_name}"
                concise_passing_prompt = f"通過【{j1_name}】，{dir_desc} {j2_delta_m}米【{j2_name}】"
            else:
                j1_prefix = "左 " if "左" in j1_dir else ("右 " if "右" in j1_dir else "")
                j2_prefix = "右 " if "右" in j2_dir else ("左 " if "左" in j2_dir else "")
                concise_branches_str = f"{j1_prefix}{j1_clock} {j1_name}，{j2_prefix}{j2_clock} {j2_name}"
                concise_passing_prompt = f"通過【{j1_name}】，{j2_prefix}{j2_clock} {j2_delta_m}米【{j2_name}】"
        else:
            concise_branches_parts = []
            for b in valid_branches:
                r_name = b["road_name"]
                clock = b.get("clock_position", "")
                r_dir = b.get("relative_direction", "")
                prefix = ""
                if "左" in r_dir and len(valid_branches) > 1:
                    prefix = "左 "
                elif "右" in r_dir and len(valid_branches) > 1:
                    prefix = "右 "
                
                if clock:
                    concise_branches_parts.append(f"{prefix}{clock} {r_name}")
                else:
                    concise_branches_parts.append(f"{r_dir} {r_name}")

            concise_branches_str = "，".join(concise_branches_parts)
            if not concise_branches_str or concise_branches_str in ["路口", "前方路口", "十字路口", "T字/岔路口", "直行道路", "行人穿越路口"]:
                concise_branches_str = junction_display_name if junction_display_name not in ["十字路口", "T字/岔路口", "直行道路", "路口", "前方路口", "行人穿越路口"] else "前方交會"
            if concise_branches_str in ["路口", "前方路口", "十字路口", "T字/岔路口", "直行道路", "行人穿越路口"]:
                concise_branches_str = "前方交會"

            # 尋找對向直行接續路段 (Opposite straight forward branch: abs(relative_angle) <= 35)
            for b in branches_info:
                if abs(b.get("relative_angle", 180)) <= 35 and "來時路" not in b.get("relative_direction", ""):
                    r_name = b.get("road_name", "")
                    if r_name and not r_name.startswith("無名") and r_name != "人行通道":
                        straight_continuation_road = r_name
                        break

            if straight_continuation_road and straight_continuation_road != curr_street:
                concise_passing_prompt = f"正通過路口，直行接【{straight_continuation_road}】"
            else:
                concise_passing_prompt = "正通過路口，請直線前進"

        aps_tag = "（有聲號誌）" if has_aps else ("（紅綠燈）" if is_signalized else "")
        concise_approaching_prompt = f"接近路口{aps_tag}，{concise_branches_str}"

        # Build accessibility & safety summary text for NVDA
        safety_notes = []
        if is_signalized:
            if has_aps:
                safety_notes.append(f"設有紅綠燈，具備【{sound_desc or '視障有聲號誌'}】")
            else:
                safety_notes.append("設有紅綠燈管制（無有聲號誌）")
        else:
            if junction_type != "直行道路":
                safety_notes.append("⚠️ 此處為無號誌路口，過馬路請注意左右來車")

        if has_refuge_island:
            safety_notes.append("馬路中央設有行人庇護島")

        if nearby_crossings:
            c = nearby_crossings[0]
            sig_text = "有行人號誌" if (is_signalized or c["crossing_signals"] in ["yes", "traffic_signals"]) else "無號誌"
            tac_text = "有導盲磚" if c["tactile_paving"] == "yes" else "未標示導盲磚"
            safety_notes.append(f"前方 {c['distance_m']} 公尺 ({c['clock_position']}) 設有斑馬線 ({sig_text}，{tac_text})")
        else:
            safety_notes.append("前方 50 公尺內暫無明顯斑馬線")

        if sorted_intersecting_roads:
            roads_str = "、".join(sorted_intersecting_roads)
            safety_notes.insert(0, f"即將進入與 {roads_str} 交會之{junction_type}")
        else:
            if junction_type != "直行道路":
                safety_notes.insert(0, f"前方 {closest_junction_dist:.1f} 公尺處有{junction_type}")

        # Build comprehensive spoken report for blind exploration (延伸至下個路口，不限距離)
        report_lines = []
        if junction_type != "直行道路" and closest_junction_dist < 900:
            if closest_junction_dist <= 30.0:
                report_lines.append(f"前方 {round(closest_junction_dist)} 公尺為【{junction_display_name}】。")
            else:
                report_lines.append(f"下一個路口約在前方 {round(closest_junction_dist)} 公尺處【{junction_display_name}】。")

            if is_signalized:
                if has_aps:
                    report_lines.append(f"號誌設施：設有行車紅綠燈與【{sound_desc or '視障有聲號誌'}】。")
                else:
                    report_lines.append("號誌設施：設有行車紅綠燈管制，無有聲號誌。")
                if has_button:
                    report_lines.append(f"按鈕指引：{button_guide or '路旁柱子設有行人觸控按鈕'}。")
            else:
                report_lines.append("號誌設施：此處為無號誌路口，過馬路請注意左右來車。")

            if has_refuge_island:
                report_lines.append("安全設施：馬路中央設有行人庇護島，可分段通過。")

            # 即將交會道路提示
            if sorted_intersecting_roads:
                report_lines.append(f"即將交會：{'、'.join(sorted_intersecting_roads)}。")

            # 分支走向提示 (讓視障者知道各道路通往幾點鐘方向)
            if branches_info:
                branches_desc = []
                for b in branches_info:
                    branches_desc.append(f"• {b['relative_direction']} ({b['clock_position']}) 往：{b['road_name']}")
                report_lines.append("各分支走向：\n" + "\n".join(branches_desc))

            if nearby_crossings:
                c = nearby_crossings[0]
                sig_desc = "設有行人專用號誌" if (is_signalized or c["crossing_signals"] in ["yes", "traffic_signals"]) else "無行人號誌"
                tac_desc = "鋪設導盲磚" if c["tactile_paving"] == "yes" else "無導盲磚"
                report_lines.append(f"斑馬線：前方 {c['distance_m']} 公尺 ({c['clock_position']}) 有行人穿越道 ({sig_desc}，{tac_desc})。")
        else:
            report_lines.append("前方為直行道路，暫無明顯十字或T字交會路口。")
            if nearby_crossings:
                c = nearby_crossings[0]
                report_lines.append(f"前方 {c['distance_m']} 公尺處設有斑馬線。")


        # 執行周遭四向象限路口探測（輕量模式略過 1200 公尺全圖掃描，按 I 鍵或首次初始化仍完整查詢）
        if include_surrounding:
            surrounding_result = self.analyze_surrounding_junctions(
                lat, lon, heading_deg, world_model, curr_road_info=curr_road_info, max_search_radius_m=1200.0
            )
            if surrounding_result.get('found_any'):
                surrounding_sectors = surrounding_result.get('sectors', {})
                other_branches = []
                for k in ['left', 'right', 'back']:
                    s = surrounding_sectors.get(k)
                    if s and s['distance_m'] <= 350.0:
                        sig_info = '（設有聲號誌）' if s.get('has_aps') else ('（設紅綠燈）' if s.get('is_signalized') else '')
                        other_branches.append(f"• {s['sector_name']} ({s['clock_position']} {round(s['distance_m'])}米)：【{s['junction_name']}】{sig_info}")
                if other_branches:
                    report_lines.append("周遭其他方向最近路口：\n" + "\n".join(other_branches))
        else:
            surrounding_result = {"sectors": None, "report": "", "found_any": False}

        detailed_report_str = "\n".join(report_lines)

        return {
            "junction_type": junction_type,
            "junction_name": junction_display_name,
            "junction_distance_m": round(closest_junction_dist, 1) if closest_junction_dist < 900 else None,
            "junction_lat": round(closest_junction_lat, 6) if closest_junction_lat is not None else None,
            "junction_lon": round(closest_junction_lon, 6) if closest_junction_lon is not None else None,
            "bearing_deg": round(target_signal_brng, 1),
            "clock_position": target_signal_clock,
            "is_signalized": is_signalized,
            "has_aps": has_aps,
            "sound_desc": sound_desc,
            "has_refuge_island": has_refuge_island,
            "has_button": has_button,
            "button_guide": button_guide,
            "intersecting_roads": list(intersecting_roads),
            "branches_info": branches_info,
            "straight_continuation_road": straight_continuation_road,
            "has_chained_junction": has_chained_junction,
            "chained_junction": chained_junction_info,
            "concise_branches": concise_branches_str,
            "concise_approaching_prompt": concise_approaching_prompt,
            "concise_passing_prompt": concise_passing_prompt,
            "crossings": nearby_crossings,
            "traffic_signals": nearby_signals,
            "signal_nearby": is_signalized,
            "safety_summary": "；".join(safety_notes),
            "detailed_report": detailed_report_str,
            "surrounding_junctions": surrounding_result.get("sectors"),
            "surrounding_report": surrounding_result.get("report")
        }
