import collections
import os
import re
import json
import datetime
from typing import List, Dict, Any, Optional, Set, Tuple
from fastapi import HTTPException
from graph_service import (
    fetch_graph_from_neo4j,
    convert_to_response,
    serialize_props_for_neo4j,
    normalize_legacy_node_label,
    normalize_legacy_edge_type,
    _normalize_checklist_items,
)
from models import IDENTIFIER_PATTERN

PRESETS_DIR = os.path.join(os.path.dirname(__file__), "presets")
MAX_PRESET_FILE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_PRESET_NODES = 5000
MAX_PRESET_EDGES = 20000
PROTECTED_PRESET_IDS = {
    "honkai_starrail_full_qa",
    "mobile_game_qa_guide_2026_10",
    "honkai_starrail_title",
    "minimal_e2e",
}
KNOWN_DOMAIN_LABELS = (
    "Feature", "Screen", "Popup", "Component", "Content",
    "System", "Data", "TestCase", "Node", "Modal",
)

def ensure_presets_dir():
    if not os.path.exists(PRESETS_DIR):
        os.makedirs(PRESETS_DIR, exist_ok=True)

def list_presets() -> List[Dict[str, Any]]:
    """List all available presets with metadata."""
    ensure_presets_dir()
    regular_presets = []
    backup_presets = []
    
    for filename in sorted(os.listdir(PRESETS_DIR)):
        if filename.endswith(".json"):
            filepath = os.path.join(PRESETS_DIR, filename)
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    preset_id = data.get("id", os.path.splitext(filename)[0])
                    file_stem = os.path.splitext(filename)[0]
                    item = {
                        "id": preset_id,
                        "name": data.get("name", filename),
                        "description": data.get("description", ""),
                        "created_at": data.get("created_at", ""),
                        "node_count": len(data.get("nodes", [])),
                        "edge_count": len(data.get("edges", [])),
                        "is_protected": (preset_id in PROTECTED_PRESET_IDS) or (file_stem in PROTECTED_PRESET_IDS),
                    }
                    if preset_id.startswith(AUTOBACKUP_PREFIX) or filename.startswith(AUTOBACKUP_PREFIX):
                        backup_presets.append(item)
                    else:
                        regular_presets.append(item)
            except Exception as e:
                print(f"Error reading preset file {filename}: {e}")

    # 대표 실전 프리셋(honkai_starrail_full_qa)을 최상단에 배치하고, 자동 백업은 최신순으로 하단에 배치합니다.
    priority_order = {
        "honkai_starrail_full_qa": 0,
        "mobile_game_qa_guide_2026_10": 1,
        "honkai_starrail_title": 2,
        "minimal_e2e": 3,
    }
    regular_presets.sort(key=lambda p: (priority_order.get(p["id"], 10), p["id"]))
    backup_presets.sort(key=lambda p: p["id"], reverse=True)
    return regular_presets + backup_presets

def _resolve_preset_path(preset_id: str) -> str:
    """
    프리셋 ID의 경로 탐색(Path Traversal) 공격을 검증하고, PRESETS_DIR 내부의 절대 경로를 반환합니다.
    - .., /, \\, \\0 포함 또는 허용되지 않는 문자열 패턴 시 HTTP 400 Bad Request
    - 정규화된 경로가 PRESETS_DIR 범위를 벗어날 경우 HTTP 400 Bad Request
    - 안전한 ID이지만 파일이 존재하지 않는 경우 HTTP 404 Not Found
    """
    ensure_presets_dir()

    if not isinstance(preset_id, str) or not preset_id.strip():
        raise HTTPException(status_code=400, detail="프리셋 ID가 올바르지 않습니다.")

    # 1. 경로 순회 및 디렉터리 구분자 차단
    if ".." in preset_id or "/" in preset_id or "\\" in preset_id or "\0" in preset_id:
        raise HTTPException(status_code=400, detail="경로 순회(Path Traversal) 문자가 포함되어 있습니다.")

    # 2. 영문/숫자/언더스코어/하이픈 및 선택적 .json 확장자만 허용
    if not re.fullmatch(r"^[A-Za-z0-9_\-]+(?:\.json)?$", preset_id):
        raise HTTPException(status_code=400, detail="프리셋 ID 규격이 올바르지 않습니다.")

    # 기본 .json 접미사 결합
    filename = preset_id if preset_id.endswith(".json") else f"{preset_id}.json"
    target_path = os.path.join(PRESETS_DIR, filename)

    real_dir = os.path.realpath(PRESETS_DIR)
    real_file = os.path.realpath(target_path)

    # 3. 디렉터리 경계 탈출 여부 엄격 검증
    try:
        if os.path.commonpath([real_dir, real_file]) != real_dir or real_file == real_dir:
            raise HTTPException(status_code=400, detail="허용되지 않는 프리셋 경로입니다.")
    except ValueError:
        # 윈도우 드라이브가 다른 경우 ValueError 발생
        raise HTTPException(status_code=400, detail="허용되지 않는 프리셋 경로입니다.")

    if not os.path.exists(real_file):
        # .json 없이 저장된 프리셋 파일 대체 탐색
        alt_path = os.path.join(PRESETS_DIR, preset_id)
        real_alt = os.path.realpath(alt_path)
        try:
            if os.path.commonpath([real_dir, real_alt]) != real_dir or real_alt == real_dir:
                raise HTTPException(status_code=400, detail="허용되지 않는 프리셋 경로입니다.")
        except ValueError:
            raise HTTPException(status_code=400, detail="허용되지 않는 프리셋 경로입니다.")

        if os.path.exists(real_alt) and not os.path.isdir(real_alt):
            return real_alt

        raise HTTPException(status_code=404, detail=f"Preset '{preset_id}' not found.")

    if os.path.isdir(real_file):
        raise HTTPException(status_code=400, detail="프리셋 경로는 파일이어야 합니다.")

    return real_file

def get_preset(preset_id: str) -> Dict[str, Any]:
    """Retrieve the full content of a specific preset safely."""
    filepath = _resolve_preset_path(preset_id)
    try:
        file_size = os.path.getsize(filepath)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to stat preset: {str(e)}")
    if file_size > MAX_PRESET_FILE_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"프리셋 파일 크기가 허용 한도({MAX_PRESET_FILE_BYTES // (1024 * 1024)}MB)를 초과했습니다."
        )
            
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read preset: {str(e)}")

def _validate_identifier(value: str, kind: str) -> str:
    """
    프리셋 파일의 라벨/관계 타입은 Cypher 쿼리에 문자열로 삽입되므로,
    API 입력과 동일한 IDENTIFIER_PATTERN으로 검증합니다. (변조된 프리셋 파일에 의한 인젝션 방지)
    """
    if not isinstance(value, str) or not re.fullmatch(IDENTIFIER_PATTERN, value):
        raise ValueError(f"프리셋에 허용되지 않는 {kind} 값이 있습니다: {value!r}")
    return value

def load_preset_to_neo4j(session, preset_id: str, clean: bool = False) -> Dict[str, Any]:
    """
    Load a preset into Neo4j, either replacing (clean) or merging.
    clean=True는 DB 전체를 교체하므로, 호출 측(main.py)에서 자동 백업을 먼저 수행해야 합니다.
    전체 과정은 단일 트랜잭션으로 수행되어, 중간 실패 시 기존 데이터가 그대로 유지됩니다.
    """
    preset_data = get_preset(preset_id)
    nodes = preset_data.get("nodes", [])
    edges = preset_data.get("edges", [])
    if len(nodes) > MAX_PRESET_NODES:
        raise HTTPException(status_code=400, detail=f"프리셋 노드 수가 허용 한도({MAX_PRESET_NODES}개)를 초과했습니다.")
    if len(edges) > MAX_PRESET_EDGES:
        raise HTTPException(status_code=400, detail=f"프리셋 엣지 수가 허용 한도({MAX_PRESET_EDGES}개)를 초과했습니다.")

    # 쓰기 전에 모든 식별자를 먼저 검증하여, 잘못된 파일이면 아무것도 변경하지 않습니다.
    for n in nodes:
        _validate_identifier(n.get("label", "Node"), "라벨")
    for e in edges:
        _validate_identifier(e.get("type", "Depends_On"), "관계 타입")

    tx = session.begin_transaction()
    try:
        if clean:
            tx.run("MATCH (n) DETACH DELETE n")

        id_to_elem_id = {}

        # 1. Create Nodes
        for n in nodes:
            label = n.get("label", "Node")
            n_id = n.get("id")
            name = n.get("name", n_id)
            aliases = n.get("aliases", [])
            description = n.get("description", "")
            test_status = n.get("test_status", "Untested")
            raw_props = dict(n.get("properties", {}))
            if n.get("is_manual_override") is True and "is_manual_override" not in raw_props:
                raw_props["is_manual_override"] = True
            if n.get("override_reason") and "override_reason" not in raw_props:
                raw_props["override_reason"] = n.get("override_reason")
            props = serialize_props_for_neo4j(raw_props)

            # Safe cypher creation (clean=True uses CREATE; clean=False uses MERGE by id to prevent duplicate nodes)
            if clean or not n_id:
                query = f"""
                CREATE (n:`{label}`)
                SET n.id = $id,
                    n.name = $name,
                    n.aliases = $aliases,
                    n.description = $description,
                    n.test_status = $test_status,
                    n += $props
                RETURN elementId(n) AS elem_id
                """
            else:
                stale_labels = [lbl for lbl in KNOWN_DOMAIN_LABELS if lbl != label]
                remove_labels_clause = (
                    "REMOVE " + ", ".join(f"n:`{lbl}`" for lbl in stale_labels)
                    if stale_labels
                    else ""
                )
                query = f"""
                MERGE (n {{id: $id}})
                {remove_labels_clause}
                SET n:`{label}`,
                    n.name = $name,
                    n.aliases = $aliases,
                    n.description = $description,
                    n.test_status = $test_status,
                    n += $props
                RETURN elementId(n) AS elem_id
                """
            res = tx.run(query, id=n_id, name=name, aliases=aliases, description=description, test_status=test_status, props=props)
            record = res.single()
            if record:
                elem_id = record["elem_id"]
                id_to_elem_id[n_id] = elem_id

        # 2. Create Edges (UNWIND batching by edge type for large 300+ edge presets)
        created_edges_count = 0
        batched_by_type: Dict[str, List[Dict[str, Any]]] = {}
        fallback_edges: List[Dict[str, Any]] = []

        for e in edges:
            source_key = e.get("source")
            target_key = e.get("target")
            e_type = e.get("type", "Depends_On")
            action = e.get("action") or e.get("properties", {}).get("action", "")
            test_status = e.get("test_status", "Untested")
            raw_edge_props = dict(e.get("properties", {}))
            if str(e_type).upper() == "RETURN" and "weight" not in raw_edge_props:
                raw_edge_props["weight"] = 0
            props = serialize_props_for_neo4j(raw_edge_props)

            source_elem = id_to_elem_id.get(source_key)
            target_elem = id_to_elem_id.get(target_key)

            if source_elem and target_elem:
                batched_by_type.setdefault(e_type, []).append({
                    "s_id": source_elem,
                    "t_id": target_elem,
                    "action": action,
                    "test_status": test_status,
                    "props": props,
                })
            else:
                fallback_edges.append({
                    "source_key": source_key,
                    "target_key": target_key,
                    "e_type": e_type,
                    "action": action,
                    "test_status": test_status,
                    "props": props,
                })

        for e_type, batch in batched_by_type.items():
            if clean:
                edge_query = f"""
                UNWIND $batch AS item
                MATCH (s), (t)
                WHERE elementId(s) = item.s_id AND elementId(t) = item.t_id
                CREATE (s)-[r:`{e_type}`]->(t)
                SET r.action = item.action,
                    r.test_status = item.test_status,
                    r += item.props
                RETURN count(r) AS cnt
                """
            else:
                edge_query = f"""
                UNWIND $batch AS item
                MATCH (s), (t)
                WHERE elementId(s) = item.s_id AND elementId(t) = item.t_id
                MERGE (s)-[r:`{e_type}` {{action: item.action}}]->(t)
                SET r.test_status = item.test_status,
                    r += item.props
                RETURN count(r) AS cnt
                """
            res = tx.run(edge_query, batch=batch)
            record = res.single()
            if record and isinstance(record.get("cnt") if hasattr(record, "get") else None, int):
                created_edges_count += record["cnt"]
            elif record:
                try:
                    cnt_val = record["cnt"]
                    created_edges_count += cnt_val if isinstance(cnt_val, int) else len(batch)
                except Exception:
                    created_edges_count += len(batch)

        for fe in fallback_edges:
            e_type = fe["e_type"]
            if clean:
                edge_query = f"""
                MATCH (s {{id: $source_key}}), (t {{id: $target_key}})
                CREATE (s)-[r:`{e_type}`]->(t)
                SET r.action = $action,
                    r.test_status = $test_status,
                    r += $props
                RETURN elementId(r) AS elem_id
                """
            else:
                edge_query = f"""
                MATCH (s {{id: $source_key}}), (t {{id: $target_key}})
                MERGE (s)-[r:`{e_type}` {{action: $action}}]->(t)
                SET r.test_status = $test_status,
                    r += $props
                RETURN elementId(r) AS elem_id
                """
            res = tx.run(
                edge_query,
                source_key=fe["source_key"],
                target_key=fe["target_key"],
                action=fe["action"],
                test_status=fe["test_status"],
                props=fe["props"],
            )
            if res.single():
                created_edges_count += 1

        tx.commit()
    except Exception:
        tx.rollback()
        raise
    finally:
        tx.close()

    return {
        "status": "success",
        "preset_id": preset_id,
        "nodes_created": len(nodes),
        "edges_created": created_edges_count,
        "clean_mode": clean
    }

def save_current_graph_as_preset(session, preset_id: str, name: str, description: str) -> Dict[str, Any]:
    """Export the active Neo4j graph into a new preset JSON file."""
    ensure_presets_dir()
    
    # Sanitize preset_id
    safe_id = "".join([c if c.isalnum() or c in ("-", "_") else "_" for c in preset_id.strip()]).lower()
    if not safe_id:
        safe_id = f"preset_{int(datetime.datetime.now().timestamp())}"
    if safe_id in PROTECTED_PRESET_IDS:
        raise HTTPException(status_code=403, detail=f"기본 제공 샘플 프리셋('{safe_id}')은 덮어쓸 수 없습니다. 새 ID로 저장해 주세요.")
        
    full_graph = fetch_graph_from_neo4j(session)
    response_data = convert_to_response(full_graph)
    
    nodes_export = []
    # elementId -> 내보내기 ID 매핑. 엣지의 source/target도 같은 ID로 변환해야 복원 시 연결이 유지됩니다.
    # (id 속성이 중복되는 경우 복원 시 엉뚱한 노드에 연결되지 않도록 elementId로 대체합니다.)
    elem_to_export_id = {}
    used_ids = set()
    for n in response_data.nodes:
        semantic_id = full_graph.nodes[n.id].get("semantic_id") if n.id in full_graph else None
        export_id = semantic_id or n.properties.get("id") or n.id
        if export_id in used_ids:
            export_id = n.id
        used_ids.add(export_id)
        elem_to_export_id[n.id] = export_id
        exported_props = {k: v for k, v in n.properties.items() if k not in ("id", "name", "aliases", "test_status", "description")}
        if getattr(n, "is_manual_override", False):
            exported_props["is_manual_override"] = True
            if getattr(n, "override_reason", None):
                exported_props["override_reason"] = n.override_reason
        nodes_export.append({
            "id": export_id,
            "label": n.label,
            "name": n.name,
            "aliases": n.aliases,
            "description": n.properties.get("description", ""),
            "test_status": n.test_status,
            "properties": exported_props
        })
        
    edges_export = []
    for e in response_data.edges:
        edges_export.append({
            "source": elem_to_export_id.get(e.source, e.source),
            "target": elem_to_export_id.get(e.target, e.target),
            "type": e.type,
            "action": e.action,
            "test_status": e.test_status,
            "properties": e.properties
        })
        
    preset_data = {
        "id": safe_id,
        "name": name.strip() or safe_id,
        "description": description.strip(),
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "nodes": nodes_export,
        "edges": edges_export
    }
    
    filepath = os.path.join(PRESETS_DIR, f"{safe_id}.json")
    real_dir = os.path.realpath(PRESETS_DIR)
    real_file = os.path.realpath(filepath)
    if os.path.commonpath([real_dir, real_file]) != real_dir or real_file == real_dir:
        raise HTTPException(status_code=400, detail="유효하지 않은 프리셋 저장 경로입니다.")

    with open(real_file, "w", encoding="utf-8") as f:
        json.dump(preset_data, f, ensure_ascii=False, indent=2)
        
    return {
        "status": "success",
        "preset_id": safe_id,
        "name": preset_data["name"],
        "node_count": len(nodes_export),
        "edge_count": len(edges_export)
    }

# ─── Auto Backup ────────────────────────────────────────────────────
# 파괴적 작업(워크스페이스 clean 적용, 프리셋 Clean Load) 직전에 현재 그래프 전체를 프리셋 파일로 저장합니다.
# 복원은 프리셋 관리 화면에서 '_autobackup_' 항목을 불러오면 됩니다. (git에는 커밋되지 않도록 .gitignore 처리)

AUTOBACKUP_PREFIX = "_autobackup_"
AUTOBACKUP_KEEP = 10

def create_auto_backup(session, reason: str) -> Dict[str, Any]:
    """현재 그래프를 '_autobackup_YYYYMMDD_HHMMSS_ffffff' 프리셋으로 저장하고, 최근 AUTOBACKUP_KEEP개만 남깁니다."""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    result = save_current_graph_as_preset(
        session,
        f"{AUTOBACKUP_PREFIX}{stamp}",
        f"자동 백업 {stamp[:15]}",
        f"자동 백업 사유: {reason}"
    )
    prune_auto_backups()
    return result

def delete_preset(preset_id: str) -> Dict[str, Any]:
    """사용자 생성 프리셋 또는 자동 백업 파일을 삭제합니다 (기본 샘플 프리셋은 보호)."""
    normalized_id = (preset_id or "").strip()
    if normalized_id.endswith(".json"):
        normalized_id = normalized_id[:-5]
    if normalized_id in PROTECTED_PRESET_IDS:
        raise HTTPException(status_code=403, detail=f"기본 제공 샘플 프리셋('{normalized_id}')은 삭제할 수 없습니다.")

    filepath = _resolve_preset_path(preset_id)
    file_stem = os.path.splitext(os.path.basename(filepath))[0]
    if file_stem in PROTECTED_PRESET_IDS:
        raise HTTPException(status_code=403, detail=f"기본 제공 샘플 프리셋('{file_stem}')은 삭제할 수 없습니다.")

    os.remove(filepath)
    return {
        "status": "success",
        "deleted_preset_id": file_stem,
    }


def normalize_preset_payload(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, int]]:
    """
    외부에서 가져오는 구버전 프리셋 JSON(Modal/API/UI_Element 라벨, 대문자 CONTAINS/HAS 엣지,
    checked 불리언 체크리스트, Return weight 누락, 동일 스코프 중복 이름 등)을 현행 SSOT 스키마로 변환합니다.
    """
    stats = {
        "labels_migrated": 0,
        "edges_migrated": 0,
        "checklists_migrated": 0,
        "props_normalized": 0,
        "duplicate_names_resolved": 0,
    }

    parent_by_child_id: Dict[str, str] = {}
    norm_edges: List[Dict[str, Any]] = []
    for raw_e in edges:
        if not isinstance(raw_e, dict):
            norm_edges.append(raw_e)
            continue
        e = dict(raw_e)
        orig_type = str(e.get("type") or "Transition")
        target_type = normalize_legacy_edge_type(orig_type)
        if target_type != orig_type:
            e["type"] = target_type
            stats["edges_migrated"] += 1
        else:
            e["type"] = orig_type

        e_props = dict(e.get("properties") or {})
        if target_type == "Return" and e_props.get("weight") != 0:
            e_props["weight"] = 0
            e["properties"] = e_props
            stats["props_normalized"] += 1

        if target_type == "Contains":
            src_k = str(e.get("source") or "").strip()
            tgt_k = str(e.get("target") or "").strip()
            if src_k and tgt_k and tgt_k not in parent_by_child_id:
                parent_by_child_id[tgt_k] = src_k
        norm_edges.append(e)

    scope_seen_names: Dict[tuple, Set[str]] = collections.defaultdict(set)
    norm_nodes: List[Dict[str, Any]] = []

    for raw_n in nodes:
        if not isinstance(raw_n, dict):
            norm_nodes.append(raw_n)
            continue
        n = dict(raw_n)
        orig_label = str(n.get("label") or "Node")
        target_label = normalize_legacy_node_label(orig_label)
        if target_label != orig_label:
            n["label"] = target_label
            stats["labels_migrated"] += 1
        else:
            n["label"] = orig_label

        props = dict(n.get("properties") or {})
        if isinstance(props.get("is_global"), bool):
            props["is_global"] = "true" if props["is_global"] else "false"
            stats["props_normalized"] += 1

        raw_cl = props.get("checklist")
        if isinstance(raw_cl, str):
            try:
                parsed = json.loads(raw_cl)
                if isinstance(parsed, list):
                    raw_cl = parsed
            except Exception:
                pass
        if isinstance(raw_cl, list) and len(raw_cl) > 0:
            needs_cl = any(
                not isinstance(it, dict)
                or "checked" in it
                or not it.get("id")
                or it.get("status") not in ("Untested", "Passed", "Failed", "Blocked")
                for it in raw_cl
            )
            if needs_cl:
                cleaned_cl = []
                for it in _normalize_checklist_items(raw_cl):
                    c_it = dict(it)
                    c_it.pop("checked", None)
                    cleaned_cl.append(c_it)
                props["checklist"] = cleaned_cl
                stats["checklists_migrated"] += 1

        nid = str(n.get("id") or "").strip()
        is_glob = str(props.get("is_global", "false")).lower() == "true"
        parent_id = None if is_glob else parent_by_child_id.get(nid)
        dom_low = str(props.get("domain") or "").strip().lower()
        scope_key = ("global",) if is_glob else (("child", parent_id) if parent_id else ("root", dom_low))

        curr_name = str(n.get("name") or nid).strip()
        if curr_name:
            used = scope_seen_names[scope_key]
            if curr_name in used:
                seq = 2
                cand = f"{curr_name} #{seq}"
                while cand in used:
                    seq += 1
                    cand = f"{curr_name} #{seq}"
                used.add(cand)
                n["name"] = cand
                stats["duplicate_names_resolved"] += 1
            else:
                used.add(curr_name)

        n["properties"] = props
        norm_nodes.append(n)

    stats["total_changes"] = sum(stats.values())
    return norm_nodes, norm_edges, stats


def import_preset_json(payload: Dict[str, Any]) -> Dict[str, Any]:
    """외부 프리셋 JSON 데이터를 검증(및 선택적 레거시 스키마 정규화) 후 PRESETS_DIR에 새 프리셋 파일로 저장합니다."""
    ensure_presets_dir()

    raw_id = str(payload.get("id") or "").strip()
    if not raw_id:
        raise HTTPException(status_code=400, detail="프리셋 ID가 비어 있습니다.")

    safe_id = "".join([c if c.isalnum() or c in ("-", "_") else "_" for c in raw_id]).lower()
    if not safe_id:
        raise HTTPException(status_code=400, detail="유효하지 않은 프리셋 ID입니다.")
    if safe_id in PROTECTED_PRESET_IDS:
        raise HTTPException(status_code=403, detail=f"기본 제공 샘플 프리셋('{safe_id}')은 덮어쓸 수 없습니다.")

    nodes = payload.get("nodes")
    edges = payload.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise HTTPException(status_code=400, detail="프리셋 JSON에는 'nodes' 및 'edges' 배열이 포함되어야 합니다.")
    if len(nodes) > MAX_PRESET_NODES:
        raise HTTPException(status_code=400, detail=f"프리셋 노드 수가 허용 한도({MAX_PRESET_NODES}개)를 초과했습니다.")
    if len(edges) > MAX_PRESET_EDGES:
        raise HTTPException(status_code=400, detail=f"프리셋 엣지 수가 허용 한도({MAX_PRESET_EDGES}개)를 초과했습니다.")

    migration_stats: Optional[Dict[str, int]] = None
    if payload.get("normalize_legacy", True):
        nodes, edges, migration_stats = normalize_preset_payload(nodes, edges)

    try:
        for n in nodes:
            if not isinstance(n, dict):
                raise ValueError("노드 항목은 JSON 객체여야 합니다.")
            _validate_identifier(str(n.get("label") or "Node"), "라벨")
        for e in edges:
            if not isinstance(e, dict):
                raise ValueError("엣지 항목은 JSON 객체여야 합니다.")
            _validate_identifier(str(e.get("type") or "Depends_On"), "관계 타입")
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    preset_data = {
        "id": safe_id,
        "name": str(payload.get("name") or safe_id).strip() or safe_id,
        "description": str(payload.get("description") or "").strip(),
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "nodes": nodes,
        "edges": edges,
    }

    serialized = json.dumps(preset_data, ensure_ascii=False, indent=2)
    if len(serialized.encode("utf-8")) > MAX_PRESET_FILE_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"프리셋 파일 크기가 허용 한도({MAX_PRESET_FILE_BYTES // (1024 * 1024)}MB)를 초과했습니다.",
        )

    filepath = os.path.join(PRESETS_DIR, f"{safe_id}.json")
    real_dir = os.path.realpath(PRESETS_DIR)
    real_file = os.path.realpath(filepath)
    if os.path.commonpath([real_dir, real_file]) != real_dir or real_file == real_dir:
        raise HTTPException(status_code=400, detail="유효하지 않은 프리셋 저장 경로입니다.")

    with open(real_file, "w", encoding="utf-8") as f:
        f.write(serialized)

    res_body: Dict[str, Any] = {
        "status": "success",
        "preset_id": safe_id,
        "name": preset_data["name"],
        "node_count": len(nodes),
        "edge_count": len(edges),
    }
    if migration_stats is not None:
        res_body["migration"] = migration_stats
    return res_body


def prune_auto_backups(keep: int = AUTOBACKUP_KEEP) -> List[str]:
    """오래된 자동 백업 파일을 삭제합니다. 파일명에 시각이 포함되어 있으므로 이름순 정렬 = 시간순 정렬입니다."""
    ensure_presets_dir()
    backups = sorted(f for f in os.listdir(PRESETS_DIR)
                     if f.startswith(AUTOBACKUP_PREFIX) and f.endswith(".json"))
    removed = []
    for f in backups[:-keep] if keep > 0 else backups:
        os.remove(os.path.join(PRESETS_DIR, f))
        removed.append(f)
    return removed
