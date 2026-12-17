import networkx as nx
from typing import List, Optional, Any, Dict, Set
from models import (
    NodeModel, EdgeModel, GraphResponse,
    NodeStatusSummary, RootCauseInfo, ImpactScopeResponse,
    CrossCuttingAuditResponse, NextTestTarget, IDENTIFIER_PATTERN,
    BatchSubgraphRequest, BatchStatusRequest
)

import collections
import datetime
import json
import re

ALIAS_MAP = {
    "front-end": "frontend",
    "back-end": "backend",
    "db": "database",
    "ui": "ui",
    "ux": "ux",
    "api": "api"
}

CANONICAL_VALUES = set(ALIAS_MAP.values())

# ─── Reserved Properties (스키마 예약어 보호) ─────────────────────────
# Neo4j 원시 속성 딕셔너리에서 NodeModel/EdgeModel의 최상위 명시적 필드와 겹치는 키를 분리합니다.
RESERVED_NODE_PROPERTIES = {
    "id",
    "name",
    "label",
    "aliases",
    "test_status",
    "is_manual_override",
    "override_reason",
}

RESERVED_EDGE_PROPERTIES = {
    "id",
    "source",
    "target",
    "type",
    "action",
    "test_status",
}


MAX_PROPERTY_KEY_LENGTH = 128


def _is_safe_property_key(key: Any, reserved: Set[str]) -> bool:
    """속성 키가 예약어가 아니며, 제어 문자(Null 바이트 등)를 포함하지 않고 길이 한도 이내인지 검증합니다."""
    if not isinstance(key, str) or not key or len(key) > MAX_PROPERTY_KEY_LENGTH:
        return False
    if key in reserved:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in key):
        return False
    return True


def sanitize_node_properties(props: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """노드 속성 딕셔너리에서 최상위 예약어 필드를 제거합니다."""
    if not props:
        return {}
    return {k: v for k, v in props.items() if _is_safe_property_key(k, RESERVED_NODE_PROPERTIES)}


def sanitize_edge_properties(props: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """엣지 속성 딕셔너리에서 최상위 예약어 필드를 제거합니다."""
    if not props:
        return {}
    return {k: v for k, v in props.items() if _is_safe_property_key(k, RESERVED_EDGE_PROPERTIES)}


def _normalize_aliases(aliases: Any) -> List[str]:
    """
    별칭(Aliases) 목록을 정규화합니다.
    - ALIAS_MAP 및 CANONICAL_VALUES에 정의된 사전식 동의어는 표준형(소문자)으로 매핑합니다.
    - 그 외 사용자 정의 별칭(e.g., 'iOS', 'PvP', 'gRPC')은 원래의 대소문자를 그대로 보존합니다.
    - 대소문자 구분 없이 중복을 제거하되 최초 등록된 표기와 순서를 유지합니다.
    """
    if aliases is None:
        return []

    raw_list = []
    if isinstance(aliases, str):
        raw_list = [aliases]
    else:
        try:
            raw_list = [str(a) for a in aliases if a is not None]
        except (TypeError, ValueError):
            raw_list = [str(aliases)]

    standardized = []
    for a in raw_list:
        a_str = a.strip()
        if not a_str:
            continue
        a_lower = a_str.lower()
        if a_lower in ALIAS_MAP:
            standardized.append(ALIAS_MAP[a_lower])
        elif a_lower in CANONICAL_VALUES:
            standardized.append(a_lower)
        else:
            standardized.append(a_str)

    result = []
    seen_lower = set()
    for s in standardized:
        if s.lower() not in seen_lower:
            seen_lower.add(s.lower())
            result.append(s)
    return result

def _normalize_string(val: Any) -> Any:
    if not isinstance(val, str):
        return val
    val_lower = val.lower()
    if val_lower in ALIAS_MAP:
        return ALIAS_MAP[val_lower]
    elif val_lower in CANONICAL_VALUES:
        return val_lower
    return val.title()


# ─── JSON 속성 직렬화 (B안 노드 내부 체크리스트) ─────────────────────
# Neo4j 속성은 원시값/원시값 배열만 저장할 수 있어, 맵 배열인 checklist는 JSON 문자열로 저장합니다.
# 읽을 때(fetch_graph_from_neo4j, /api/nodes/{id})는 다시 리스트로 복원해 API에는 항상 배열로 노출합니다.
JSON_PROPERTY_KEYS = {"checklist"}


def serialize_props_for_neo4j(props: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """맵/맵 배열 같은 중첩 값을 JSON 문자열로 바꿔 Neo4j에 저장 가능한 형태로 만듭니다."""
    if not props:
        return {} if props is None else props
    result = {}
    for k, v in props.items():
        if isinstance(v, dict) or (isinstance(v, list) and any(isinstance(i, (dict, list)) for i in v)):
            result[k] = json.dumps(v, ensure_ascii=False)
        elif k in JSON_PROPERTY_KEYS and isinstance(v, list):
            # 빈 체크리스트([])도 문자열로 저장해 읽기 경로를 단일화합니다.
            result[k] = json.dumps(v, ensure_ascii=False)
        else:
            result[k] = v
    return result


def deserialize_props_from_neo4j(props: Dict[str, Any]) -> Dict[str, Any]:
    """JSON_PROPERTY_KEYS에 해당하는 문자열 속성을 리스트/맵으로 복원합니다. (파싱 실패 시 원본 유지)"""
    for k in JSON_PROPERTY_KEYS:
        v = props.get(k)
        if isinstance(v, str):
            try:
                props[k] = json.loads(v)
            except (ValueError, TypeError):
                pass
    return props


# ─── Living TC 상태 합성 (TESTCASE_MODELING_AND_STATE_PROPAGATION.md 3.4 / 4.2) ─────
# 엣지 타입별 역할:
#   - RETURN      : 상태 전파 OFF (뒤로가기/팝업 닫기). 집계에서 완전히 제외해 순환 Deadlock 방지.
#   - DEPENDS_ON  : 선행 조건(게이트). 출발 노드가 Failed/Blocked면 타겟은 Blocked, 해제되면 차단만 풀림(Untested).
#   - TESTS       : 롤업. 타겟(Component)의 상태는 연결된 TC(출발 노드)들의 상태를 종합해 산출.
#   - 그 외(Transition/Contains 등 흐름 엣지): 기존 규칙(엣지 자체의 test_status 기준) 유지.
STATUS_DEPENDENT_EDGE_TYPES = ("DEPENDS_ON", "TESTS")
FAIL_OR_BLOCK = ("Failed", "Blocked")


def checklist_status(checklist: Any) -> Optional[str]:
    """체크리스트 항목들의 종합 상태 (3.3-2 규칙). 항목이 없으면 None."""
    if not isinstance(checklist, list) or len(checklist) == 0:
        return None
    statuses = [str((item or {}).get("status") or "Untested") for item in checklist if isinstance(item, dict)]
    if not statuses:
        return None
    if "Failed" in statuses:
        return "Failed"
    if "Blocked" in statuses:
        return "Blocked"
    if all(s == "Passed" for s in statuses):
        return "Passed"
    return "Untested"


def _legacy_edge_rule(edge_statuses: List[str]) -> str:
    """기존 3.2 합성 규칙: 0개 → Untested / Failed·Blocked 포함 → Blocked / 전부 Passed → Passed / 그 외 Untested."""
    if len(edge_statuses) == 0:
        return "Untested"
    if any(s in FAIL_OR_BLOCK for s in edge_statuses):
        return "Blocked"
    if all(s == "Passed" for s in edge_statuses):
        return "Passed"
    return "Untested"


def compute_synthesized_status(current_status: Optional[str], inputs: List[Dict[str, Any]],
                               checklist: Any = None, is_global: bool = False) -> str:
    """
    타겟 노드의 새 상태를 계산하는 순수 함수 (DB 접근 없음, 프론트 statusPropagation.ts와 동일 규칙).
    inputs: [{edge_type: 'DEPENDS_ON'|'TESTS'|..., edge_status: str, src_status: str, src_is_global: bool, is_badge_attachment: bool}, ...]
    """
    current = current_status or "Untested"
    clean = [i for i in (inputs or []) if i and str(i.get("edge_type", "")).upper() != "RETURN"]

    # 전역(Badge) 노드: 배지 ✓/✖는 엣지 상태로 기록되므로 기존 엣지 기준 규칙만 적용합니다.
    if is_global:
        return _legacy_edge_rule([i.get("edge_status") or "Untested" for i in clean])

    # 비-전역(화면/컴포넌트) 노드: 전역 배지 노드(src_is_global) 및 배지 부착 엣지(is_badge_attachment)는
    # 화면/컴포넌트에 Blocked/Failed를 전파할 수 없으므로 dependency gating 및 rollup에서 완전히 제외합니다 (AI_IMPLEMENTATION_SPEC §4.3).
    clean = [
        i for i in clean
        if not i.get("src_is_global") and not i.get("is_badge_attachment")
    ]

    def _t(i):
        return str(i.get("edge_type", "")).upper()

    dep = [i for i in clean if _t(i) == "DEPENDS_ON"]
    tests = [i for i in clean if _t(i) == "TESTS"]
    flow = [i for i in clean if _t(i) not in STATUS_DEPENDENT_EDGE_TYPES]

    tests_src = [i.get("src_status") or "Untested" for i in tests]
    cl = checklist_status(checklist)
    rollup = tests_src + ([cl] if cl else [])

    # 게이트: 선행 TC(Depends_On 출발 노드)의 결함/차단, 또는 엣지 자체의 결함/차단
    gate_blocked = any((i.get("src_status") in FAIL_OR_BLOCK) or (i.get("edge_status") in FAIL_OR_BLOCK) for i in dep) \
        or any(i.get("edge_status") in FAIL_OR_BLOCK for i in flow + tests)

    # 1) 검증 TC 또는 체크리스트에 실제 결함이 있으면 Failed (차단보다 우선하는 확정 정보)
    #    또한 선행 의존성(Depends_On)이 차단되더라도, 테스터가 해당 노드에 직접 마킹한 Failed는
    #    Blocked로 덮어쓰지 않고 최우선 확정 결함으로 보존됩니다 (AI_IMPLEMENTATION_SPEC §3.6).
    if "Failed" in rollup or (current == "Failed" and not tests and not cl):
        return "Failed"
    # 2) 선행 결함/차단 → Blocked
    if gate_blocked or "Blocked" in rollup:
        return "Blocked"
    # 3) 롤업 대상(TC/체크리스트/흐름 엣지)이 있으면 전부 Passed일 때만 Passed
    derive_parts = rollup + [i.get("edge_status") or "Untested" for i in flow]
    if derive_parts:
        return "Passed" if all(s == "Passed" for s in derive_parts) else "Untested"
    # 4) 선행 조건만 있고 모두 해제됨 → 자동 차단만 풀고, 테스터가 직접 마킹한 결과는 보존
    if dep:
        return "Untested" if current == "Blocked" else current
    # 5) 입력이 전혀 없음 → 기존 규칙대로 Untested
    return "Untested"

def fetch_graph_from_neo4j(session) -> nx.MultiDiGraph:
    """Fetch the entire graph from Neo4j into a NetworkX MultiDiGraph."""
    query = """
    MATCH (n)
    OPTIONAL MATCH (n)-[r]->(m)
    RETURN n, r, m
    ORDER BY n.name, elementId(n)
    """
    result = session.run(query)

    G = nx.MultiDiGraph()
    # 허브 노드가 수십~수백 개의 간선에 연결되어 있을 때 동일 노드의 dict 변환 및 checklist JSON 역직렬화가
    # 간선 수만큼 중복 실행되지 않도록 elementId 기준으로 정확히 1회(O(N))만 파싱합니다.
    seen_node_ids: Set[str] = set()

    def _register_node_once(neo_node) -> str:
        node_id = str(neo_node.element_id)
        if node_id in seen_node_ids:
            return node_id
        seen_node_ids.add(node_id)

        node_labels = list(neo_node.labels)
        label = node_labels[0] if node_labels else "Node"

        # Extract basic properties, handle aliases safely
        name_val = neo_node.get("name")
        name = str(name_val) if name_val is not None else node_id
        aliases = _normalize_aliases(neo_node.get("aliases"))

        node_raw = dict(neo_node)
        node_props = sanitize_node_properties(deserialize_props_from_neo4j(node_raw))
        for key in ["category", "type"]:
            if key in node_props:
                node_props[key] = _normalize_string(node_props[key])
        test_status = node_raw.get("test_status", "Untested")
        is_manual_override = node_raw.get("is_manual_override")
        override_reason = node_raw.get("override_reason")

        G.add_node(
            node_id,
            label=label,
            name=name,
            aliases=aliases,
            properties=node_props,
            test_status=test_status,
            is_manual_override=is_manual_override,
            override_reason=override_reason,
            semantic_id=node_raw.get("id"),
        )
        return node_id

    for record in result:
        n = record["n"]
        n_id: Optional[str] = None
        if n is not None:
            n_id = _register_node_once(n)

        m = record["m"]
        r = record["r"]
        if n_id is not None and m is not None and r is not None:
            m_id = _register_node_once(m)

            r_id = str(r.element_id)
            r_raw = dict(r)
            r_props = sanitize_edge_properties(r_raw)
            for key in ["category", "type"]:
                if key in r_props:
                    r_props[key] = _normalize_string(r_props[key])
            r_test_status = r_raw.get("test_status", "Untested")
            normalized_edge_type = _normalize_string(r.type)

            G.add_edge(
                n_id,
                m_id,
                key=r_id,
                id=r_id,
                type=normalized_edge_type,
                action=r_raw.get("action"),
                properties=r_props,
                test_status=r_test_status,
            )

    return G

def process_graph(G: nx.MultiDiGraph, filter_str: Optional[str] = None, max_depth: Optional[int] = None) -> nx.MultiDiGraph:
    """Process graph using NetworkX based on filter and max_depth."""
    if filter_str:
        filter_lower = str(filter_str).lower()
        matched_nodes = []
        for node, data in G.nodes(data=True):
            name_val = data.get("name")
            name = str(name_val).lower() if name_val is not None else ""
            
            label_val = data.get("label")
            label = str(label_val).lower() if label_val is not None else ""
            
            aliases_val = data.get("aliases") or []
            aliases = [str(a).lower() for a in aliases_val if a is not None]
            
            if filter_lower in name or filter_lower in label or any(filter_lower in a for a in aliases):
                matched_nodes.append(node)
        
        if not matched_nodes:
            return nx.MultiDiGraph() # Return empty graph if no match
            
        depth = max_depth if max_depth is not None else 1
        
        # Multi-source BFS using deque
        visited = set(matched_nodes)
        queue = collections.deque([(n, 0) for n in matched_nodes])
        
        # Undirected view to get neighbors in both directions
        G_undirected = G.to_undirected()
        
        while queue:
            curr_node, curr_depth = queue.popleft()
            
            if curr_depth < depth:
                for neighbor in G_undirected.neighbors(curr_node):
                    if neighbor not in visited:
                        visited.add(neighbor)
                        queue.append((neighbor, curr_depth + 1))
                        
        return G.subgraph(visited).copy()
            
    return G

def convert_to_response(G: nx.MultiDiGraph, debounce_id: Optional[str] = None) -> GraphResponse:
    """Convert NetworkX MultiDiGraph to Pydantic GraphResponse."""
    nodes = []
    for node_id, data in G.nodes(data=True):
        nodes.append(NodeModel(
            id=node_id,
            label=data.get("label", "Node"),
            name=data.get("name", node_id),
            aliases=data.get("aliases", []),
            properties=sanitize_node_properties(data.get("properties", {})),
            test_status=data.get("test_status", "Untested"),
            is_manual_override=data.get("is_manual_override"),
            override_reason=data.get("override_reason")
        ))
        
    edges = []
    # For MultiDiGraph, G.edges(data=True, keys=True) returns (u, v, k, data) for each edge
    for u, v, k, data in G.edges(data=True, keys=True):
        edges.append(EdgeModel(
            id=data.get("id", k),
            source=u,
            target=v,
            type=data.get("type", "RELATED"),
            action=data.get("action"),
            properties=sanitize_edge_properties(data.get("properties", {})),
            test_status=data.get("test_status", "Untested")
        ))
        
    return GraphResponse(nodes=nodes, edges=edges, debounce_id=debounce_id)

from models import NodeCreate, NodeUpdate, EdgeCreate, EdgeUpdate

# ─── Legacy Schema Migration Maps (구버전 저장 데이터 호환 변환 표준) ─────────
OFFICIAL_NODE_LABELS = (
    "Feature", "Screen", "Popup", "Component", "Content",
    "System", "Data", "TestCase", "Node",
)
CANONICAL_NODE_LABEL_MAP = {lbl.lower(): lbl for lbl in OFFICIAL_NODE_LABELS}
LEGACY_NODE_LABEL_MAP = {
    "modal": "Popup",
    "dialog": "Popup",
    "ui_element": "Component",
    "widget": "Component",
    "button": "Component",
    "api": "System",
    "category": "System",
    "module": "System",
    "service": "System",
}

OFFICIAL_EDGE_TYPES = (
    "Transition", "Contains", "Displays", "Depends_On",
    "Triggers", "Tests", "Return",
)
CANONICAL_EDGE_TYPE_MAP = {et.lower(): et for et in OFFICIAL_EDGE_TYPES}
LEGACY_EDGE_TYPE_MAP = {
    "has": "Contains",
    "related": "Transition",
    "flow": "Transition",
}


def normalize_legacy_node_label(raw_label: Optional[str]) -> str:
    """구버전 또는 대소문자 비표준 노드 라벨을 공식 9종 표준 라벨로 매핑합니다 (미매칭 커스텀 식별자는 보존)."""
    lbl = (raw_label or "Node").strip() or "Node"
    low = lbl.lower()
    if low in CANONICAL_NODE_LABEL_MAP:
        return CANONICAL_NODE_LABEL_MAP[low]
    if low in LEGACY_NODE_LABEL_MAP:
        return LEGACY_NODE_LABEL_MAP[low]
    return lbl


def normalize_legacy_edge_type(raw_type: Optional[str]) -> str:
    """구버전(HAS, RELATED 등) 또는 대문자(CONTAINS 등) 관계 타입을 공식 7종 표준 타입으로 매핑합니다."""
    et = (raw_type or "Transition").strip() or "Transition"
    low = et.lower()
    if low in CANONICAL_EDGE_TYPE_MAP:
        return CANONICAL_EDGE_TYPE_MAP[low]
    if low in LEGACY_EDGE_TYPE_MAP:
        return LEGACY_EDGE_TYPE_MAP[low]
    return et


def create_node(session, node_data: NodeCreate) -> str:
    # 스코프 단위 이름 유일성 검사:
    # 1) 전역 노드(is_global=true): 전역 노드들 사이에서 유일
    # 2) 자식 노드(parent_scope_id 지정): 해당 상위 컨테이너의 직속 Contains/Has 자식들 사이에서 유일
    # 3) 최상위 루트 노드: 동일 domain의 비-전역 루트 노드들 사이에서 유일 (공용 팝업 #발생 UI 미구분 실수 방지)
    raw_props = node_data.properties or {}
    is_global_bool = str(raw_props.get("is_global", "false")).lower() == "true"
    domain_str = str(raw_props.get("domain") or "").strip()
    parent_scope_id = (getattr(node_data, "parent_scope_id", None) or "").strip() or None

    check_query = """
    OPTIONAL MATCH (parent)
    WHERE $parent_scope_id IS NOT NULL AND (elementId(parent) = $parent_scope_id OR parent.id = $parent_scope_id)
    WITH parent
    MATCH (n)
    WHERE n.name = $name
      AND (
        CASE
          WHEN $is_global THEN coalesce(toLower(toString(n.is_global)), 'false') = 'true'
          WHEN parent IS NOT NULL THEN EXISTS {
            MATCH (parent)-[pr]->(n)
            WHERE toUpper(type(pr)) IN ['CONTAINS', 'HAS']
          }
          ELSE coalesce(toLower(toString(n.is_global)), 'false') <> 'true'
            AND NOT EXISTS {
              MATCH (p)-[pr]->(n)
              WHERE toUpper(type(pr)) IN ['CONTAINS', 'HAS']
                AND coalesce(toLower(toString(p.is_global)), 'false') <> 'true'
            }
            AND toLower(trim(coalesce(toString(n.domain), ''))) = toLower($domain)
        END
      )
    RETURN elementId(n) as id LIMIT 1
    """
    check_result = session.run(
        check_query,
        name=node_data.name,
        is_global=is_global_bool,
        domain=domain_str,
        parent_scope_id=parent_scope_id,
    ).single()
    if check_result:
        raise ValueError("중복된 이름입니다. 동일한 상위 컨테이너 또는 동일한 도메인 루트 내에 이미 같은 이름의 노드가 존재합니다. 구분하려면 해시태그를 붙여주세요 (예: 공용 팝업#발생 UI1)")

    effective_test_status = node_data.test_status
    raw_checklist = (node_data.properties or {}).get("checklist") if node_data.properties else None
    if effective_test_status == "Untested" and isinstance(raw_checklist, list) and len(raw_checklist) > 0:
        derived_status = checklist_status(raw_checklist)
        if derived_status:
            effective_test_status = derived_status

    clean_props = sanitize_node_properties(node_data.properties)

    query = f"""
    CREATE (n:`{node_data.label}`)
    SET n += $properties,
        n.name = $name,
        n.aliases = $aliases,
        n.description = $description,

        n.test_status = $test_status,
        n.is_manual_override = $is_manual_override,
        n.override_reason = $override_reason
    RETURN elementId(n) as id
    """
    result = session.run(query, 
        name=node_data.name,
        aliases=node_data.aliases,
        description=node_data.description,

        test_status=effective_test_status,
        is_manual_override=node_data.is_manual_override,
        override_reason=node_data.override_reason,
        properties=serialize_props_for_neo4j(clean_props)
    )
    record = result.single()
    return record["id"]

def update_node(session, node_id: str, node_data: NodeUpdate):
    has_name_update = node_data.name is not None and bool(node_data.name.strip())
    has_domain_update = isinstance(node_data.properties, dict) and "domain" in node_data.properties
    has_global_update = isinstance(node_data.properties, dict) and "is_global" in node_data.properties

    if has_name_update or has_domain_update or has_global_update:
        new_domain_val = str((node_data.properties or {}).get("domain") or "").strip() if has_domain_update else ""
        new_global_val = (
            str((node_data.properties or {}).get("is_global", "false")).lower() == "true"
            if has_global_update
            else False
        )
        dup_query = """
        MATCH (self) WHERE elementId(self) = $id
        OPTIONAL MATCH (parent)-[pr]->(self)
        WHERE toUpper(type(pr)) IN ['CONTAINS', 'HAS']
          AND coalesce(toLower(toString(parent.is_global)), 'false') <> 'true'
        WITH self, head(collect(parent)) AS parent,
             CASE
               WHEN $has_new_is_global THEN $new_is_global
               ELSE coalesce(toLower(toString(self.is_global)), 'false') = 'true'
             END AS eff_global,
             CASE
               WHEN $has_new_domain THEN $new_domain
               ELSE trim(coalesce(toString(self.domain), ''))
             END AS eff_domain,
             coalesce($name, self.name) AS eff_name
        WHERE NOT (
          self.name = eff_name
          AND toLower(trim(coalesce(toString(self.domain), ''))) = toLower(eff_domain)
          AND (coalesce(toLower(toString(self.is_global)), 'false') = 'true') = eff_global
        )
        MATCH (n)
        WHERE n.name = eff_name
          AND (
            CASE
              WHEN eff_global THEN coalesce(toLower(toString(n.is_global)), 'false') = 'true'
              WHEN parent IS NOT NULL THEN EXISTS {
                MATCH (parent)-[pr2]->(n)
                WHERE toUpper(type(pr2)) IN ['CONTAINS', 'HAS']
              }
              ELSE coalesce(toLower(toString(n.is_global)), 'false') <> 'true'
                AND NOT EXISTS {
                  MATCH (p2)-[pr2]->(n)
                  WHERE toUpper(type(pr2)) IN ['CONTAINS', 'HAS']
                    AND coalesce(toLower(toString(p2.is_global)), 'false') <> 'true'
                }
                AND toLower(trim(coalesce(toString(n.domain), ''))) = toLower(eff_domain)
            END
          )
          AND elementId(n) <> $id RETURN elementId(n) AS id LIMIT 1
        """
        dup_rec = session.run(
            dup_query,
            name=node_data.name.strip() if has_name_update else None,
            id=node_id,
            has_new_domain=has_domain_update,
            new_domain=new_domain_val,
            has_new_is_global=has_global_update,
            new_is_global=new_global_val,
        ).single()
        if dup_rec and hasattr(dup_rec, "get") and dup_rec.get("id"):
            raise ValueError("중복된 이름입니다. 동일한 상위 컨테이너 또는 동일한 도메인 루트 내에 이미 같은 이름의 노드가 존재합니다. 구분하려면 해시태그를 붙여주세요 (예: 공용 팝업#발생 UI1)")

    set_clauses = []
    params = {"id": node_id}
    
    # properties를 먼저 SET 절에 배치하여 이후 명시적 필드(name, test_status 등)가 덮어쓰도록 보장
    if node_data.properties is not None:
        clean_props = sanitize_node_properties(node_data.properties)
        set_clauses.append("n += $properties")
        params["properties"] = serialize_props_for_neo4j(clean_props)
    if node_data.name is not None:
        set_clauses.append("n.name = $name")
        params["name"] = node_data.name
    if node_data.aliases is not None:
        set_clauses.append("n.aliases = $aliases")
        params["aliases"] = node_data.aliases
    if node_data.description is not None:
        set_clauses.append("n.description = $description")
        params["description"] = node_data.description



    if node_data.test_status is not None:
        set_clauses.append("n.test_status = $test_status")
        params["test_status"] = node_data.test_status
    if node_data.is_manual_override is not None:
        set_clauses.append("n.is_manual_override = $is_manual_override")
        params["is_manual_override"] = node_data.is_manual_override
    if node_data.override_reason is not None:
        set_clauses.append("n.override_reason = $override_reason")
        params["override_reason"] = node_data.override_reason
        
    set_query = "SET " + ", ".join(set_clauses) if set_clauses else ""
        
    if not set_query and node_data.label is None:
        return
        
    query = f"""
    MATCH (n) WHERE elementId(n) = $id
    {set_query}
    RETURN n
    """
    
    # First apply properties update
    if set_query:
        session.run(query, **params)
        
    # Then handle label update if provided
    if node_data.label is not None:
        # Get existing labels
        labels_result = session.run("MATCH (n) WHERE elementId(n) = $id RETURN labels(n) as labels", id=node_id).single()
        if labels_result and labels_result["labels"]:
            old_labels = labels_result["labels"]
            # Remove all old labels and set the new one
            remove_clause = " ".join([f"REMOVE n:`{l}`" for l in old_labels])
            set_label_query = f"MATCH (n) WHERE elementId(n) = $id {remove_clause} SET n:`{node_data.label}`"
            session.run(set_label_query, id=node_id)

    # ─── 연쇄 상태 전파 (TESTCASE 스펙 5.2-1) ───
    # B안 체크리스트가 갱신되면 노드 자신의 상태를 체크리스트(+입력 엣지) 기준으로 재산출합니다.
    # (빈 체크리스트는 판정 근거가 없으므로 요청에 담긴 test_status를 그대로 따릅니다.)
    new_checklist = (node_data.properties or {}).get("checklist") if node_data.properties else None
    if isinstance(new_checklist, list) and len(new_checklist) > 0:
        _recalc_single_node_status(session, node_id)

    # 상태가 바뀔 수 있는 갱신(test_status / 체크리스트 / 오버라이드 해제)이면 하류 Depends_On·Tests 노드들을 재계산합니다.
    if node_data.test_status is not None or isinstance(new_checklist, list) or node_data.is_manual_override is not None:
        _propagate_to_dependents(session, node_id)


# 순환 의존(잘못 모델링된 Depends_On 루프 등)에서도 무한 반복하지 않도록 하는 전파 스텝 상한
MAX_PROPAGATION_STEPS = 1000
CONTAINS_EDGE_TYPES = ("CONTAINS", "HAS")


def _check_contains_hierarchy_invariants(
    session,
    source_id: str,
    target_id: str,
    edge_type: str,
    exclude_edge_id: Optional[str] = None,
):
    """
    AI_IMPLEMENTATION_SPEC §5 Rule 6.1(단일 부모) 및 Rule 6.2(최대 중첩 깊이 = 1, 비-전역 컨테이너) 검증:
    1) 전역(is_global='true') 노드는 포함(Contains/Has) 계층의 부모 또는 자식이 될 수 없습니다.
    2) 대상(target) 노드는 오직 하나의 상위 컨테이너에만 속할 수 있습니다 (Single Parent).
    3) 출발(source) 노드가 이미 다른 컨테이너의 자식이거나, 대상(target) 노드가 이미 자식을 보유한 컨테이너이면
       2단계 이상 중첩(Max Depth > 1) 또는 상호 포함 순환이 되므로 차단합니다.
    """
    if str(edge_type).upper() not in CONTAINS_EDGE_TYPES:
        return

    hierarchy_query = """
    MATCH (source), (target)
    WHERE elementId(source) = $source_id AND elementId(target) = $target_id
    OPTIONAL MATCH (other_parent)-[in_r]->(target)
    WHERE toUpper(type(in_r)) IN ['CONTAINS', 'HAS']
      AND coalesce(toLower(toString(other_parent.is_global)), 'false') <> 'true'
      AND ($exclude_edge_id IS NULL OR elementId(in_r) <> $exclude_edge_id)
    OPTIONAL MATCH (grandparent)-[gp_r]->(source)
    WHERE toUpper(type(gp_r)) IN ['CONTAINS', 'HAS']
      AND coalesce(toLower(toString(grandparent.is_global)), 'false') <> 'true'
      AND ($exclude_edge_id IS NULL OR elementId(gp_r) <> $exclude_edge_id)
    OPTIONAL MATCH (target)-[ch_r]->(grandchild)
    WHERE toUpper(type(ch_r)) IN ['CONTAINS', 'HAS']
      AND coalesce(toLower(toString(grandchild.is_global)), 'false') <> 'true'
      AND ($exclude_edge_id IS NULL OR elementId(ch_r) <> $exclude_edge_id)
    OPTIONAL MATCH (source)-[sib_r]->(sibling)
    WHERE toUpper(type(sib_r)) IN ['CONTAINS', 'HAS']
      AND elementId(sibling) <> elementId(target)
      AND sibling.name = target.name
      AND ($exclude_edge_id IS NULL OR elementId(sib_r) <> $exclude_edge_id)
    RETURN (
        coalesce(toLower(toString(source.is_global)), 'false') = 'true'
        OR coalesce(toLower(toString(target.is_global)), 'false') = 'true'
    ) AS contains_global_violation,
    count(DISTINCT in_r) > 0 AS multi_parent_violation,
    (count(DISTINCT gp_r) > 0 OR count(DISTINCT ch_r) > 0) AS max_depth_violation,
    count(DISTINCT sib_r) > 0 AS duplicate_sibling_name_violation
    """
    rec = session.run(
        hierarchy_query,
        source_id=source_id,
        target_id=target_id,
        exclude_edge_id=exclude_edge_id,
    ).single()
    if not rec or not hasattr(rec, "get"):
        return

    if rec.get("contains_global_violation") is True:
        raise ValueError("전역(Global) 노드는 부모-자식 포함(Contains/Has) 계층으로 연결할 수 없습니다.")
    if rec.get("multi_parent_violation") is True:
        raise ValueError("다중 부모 위반(Single Parent): 대상 노드가 이미 다른 상위 컨테이너에 포함되어 있습니다.")
    if rec.get("max_depth_violation") is True:
        raise ValueError("최대 중첩 깊이 초과(Max Depth = 1): 이미 하위 노드를 가진 컨테이너나 다른 컨테이너의 자식 노드에는 포함(Contains/Has) 관계를 중첩할 수 없습니다.")
    if rec.get("duplicate_sibling_name_violation") is True:
        raise ValueError("중복된 이름입니다: 동일한 상위 컨테이너 안에 이미 같은 이름의 자식 노드가 존재합니다.")


def _check_dependency_cycle_and_self_loop(session, source_id: str, target_id: str, edge_type: str, exclude_edge_id: Optional[str] = None):
    """
    Depends_On 및 Tests 엣지에 대해 셀프 루프(source == target) 및 N-hop 순환 의존성을 검사합니다.
    순환이 감지되면 ValueError를 발생시켜 FastAPI에서 HTTP 400 Bad Request를 반환하도록 합니다.
    """
    if source_id == target_id:
        raise ValueError("Self-loop dependency is not allowed.")

    if str(edge_type).upper() in STATUS_DEPENDENT_EDGE_TYPES:
        if exclude_edge_id:
            cycle_query = """
            MATCH (target), (source)
            WHERE elementId(target) = $target_id AND elementId(source) = $source_id
            OPTIONAL MATCH path = (target)-[r*1..50]->(source)
            WHERE ALL(rel IN relationships(path) WHERE toUpper(type(rel)) IN ['DEPENDS_ON', 'TESTS'] AND elementId(rel) <> $edge_id)
            RETURN count(path) > 0 AS has_cycle
            """
            rec = session.run(cycle_query, target_id=target_id, source_id=source_id, edge_id=exclude_edge_id).single()
        else:
            cycle_query = """
            MATCH (target), (source)
            WHERE elementId(target) = $target_id AND elementId(source) = $source_id
            OPTIONAL MATCH path = (target)-[r*1..50]->(source)
            WHERE ALL(rel IN relationships(path) WHERE toUpper(type(rel)) IN ['DEPENDS_ON', 'TESTS'])
            RETURN count(path) > 0 AS has_cycle
            """
            rec = session.run(cycle_query, target_id=target_id, source_id=source_id).single()

        if rec and (rec.get("has_cycle") is True or rec.get("has_cycle") == 1):
            raise ValueError("Dependency cycle detected.")


def _dependent_targets(session, node_id: str) -> List[str]:
    """
    node_id의 상태를 입력으로 쓰는 하류 노드(DEPENDS_ON 후행 / TESTS 대상) 목록.
    - 출발 노드가 전역(is_global)이거나 수동 고정(is_manual_override)이면 하류 전파가 원천 차단됩니다 (빈 목록 반환).
    - 도착 노드가 전역이거나 수동 고정인 경우에도 연쇄 전파 대상에서 제외됩니다.
    - RETURN 엣지는 전파 대상에서 완전히 제외됩니다 (순환 Deadlock 방지).
    """
    downstream_query = """
    MATCH (src)-[r]->(downstream) WHERE elementId(src) = $id
      AND toUpper(type(r)) IN $dep_types
      AND coalesce(toLower(toString(src.is_global)), 'false') <> 'true'
      AND coalesce(src.is_manual_override, false) <> true
      AND coalesce(toLower(toString(downstream.is_global)), 'false') <> 'true'
      AND coalesce(downstream.is_manual_override, false) <> true
    RETURN DISTINCT elementId(downstream) AS next_id
    """
    downstream_recs = session.run(downstream_query, id=node_id, dep_types=list(STATUS_DEPENDENT_EDGE_TYPES))
    return [d["next_id"] for d in list(downstream_recs)]


def _cached_dependent_targets(
    session,
    node_id: str,
    dep_cache: Optional[Dict[str, List[str]]] = None,
) -> List[str]:
    """단일 전파 패스 동안 노드별 하류 의존 타겟 조회를 메모이제이션하여 O(|Q|^2) N+1 DB 왕복을 방지합니다."""
    if dep_cache is not None and node_id in dep_cache:
        return dep_cache[node_id]
    targets = _dependent_targets(session, node_id)
    if dep_cache is not None:
        dep_cache[node_id] = targets
    return targets


def _order_by_dependencies(
    session,
    node_ids: List[str],
    dep_cache: Optional[Dict[str, List[str]]] = None,
) -> List[str]:
    """
    node_ids 목록 중에서 선행 노드가 후행 노드보다 먼저 오도록 위상 정렬합니다.
    (예: [comp, tc2] 중 tc2 -> comp 의존이 있다면 tc2가 comp보다 앞에 오도록 정렬)
    """
    if len(node_ids) <= 1:
        return list(node_ids)

    id_set = set(node_ids)
    in_degrees = {nid: 0 for nid in node_ids}

    for nid in node_ids:
        targets = set(_cached_dependent_targets(session, nid, dep_cache)) & id_set
        for tgt in targets:
            in_degrees[tgt] = in_degrees.get(tgt, 0) + 1

    zero_in = [nid for nid in node_ids if in_degrees.get(nid, 0) == 0]
    non_zero = [nid for nid in node_ids if in_degrees.get(nid, 0) > 0]
    return zero_in + non_zero


def _run_propagation(session, start_ids: List[str], exclude: Optional[set] = None):
    """
    워크리스트 방식 연쇄 전파: 상태가 바뀐 노드의 하류만 다시 큐에 넣습니다.
    - processed 집합을 유지하여 한 번의 전파 패스에서 동일 노드가 중복 재계산되지 않도록 보장합니다.
    - is_manual_override 및 is_global 노드에 도달하면 즉시 전파를 중단(Boundary Termination)합니다.
    - 선행 노드가 후행 노드보다 먼저 계산되도록 위상 순서를 준수합니다.
    - exclude: 사용자가 방금 직접 마킹한 노드 — 순환이 있어도 사용자의 입력을 덮어쓰지 않습니다.
    """
    exclude = exclude or set()
    dep_cache: Dict[str, List[str]] = {}
    ordered_starts = _order_by_dependencies(session, start_ids, dep_cache=dep_cache)
    queue = collections.deque(ordered_starts)
    queued = set(ordered_starts)
    processed = set()
    steps = 0
    while queue and steps < MAX_PROPAGATION_STEPS:
        # 큐에 2개 이상의 노드가 있을 때, 큐 내의 다른 노드를 선행 조건으로 갖지 않는 노드를 우선 선택
        if len(queue) > 1:
            chosen_idx = 0
            for idx, candidate in enumerate(queue):
                is_downstream_of_queue = False
                for other in queue:
                    if other != candidate and candidate in _cached_dependent_targets(session, other, dep_cache):
                        is_downstream_of_queue = True
                        break
                if not is_downstream_of_queue:
                    chosen_idx = idx
                    break
            if chosen_idx != 0:
                nid = queue[chosen_idx]
                del queue[chosen_idx]
            else:
                nid = queue.popleft()
        else:
            nid = queue.popleft()

        queued.discard(nid)
        steps += 1
        if nid in exclude or nid in processed:
            continue
        processed.add(nid)
        # allow_global=False를 전달하여 전역 노드 및 수동 고정 노드에서 전파를 즉시 중단합니다.
        if _recalc_single_node_status(session, nid, allow_global=False):
            for nxt in _cached_dependent_targets(session, nid, dep_cache):
                if nxt not in queued and nxt not in exclude and nxt not in processed:
                    queue.append(nxt)
                    queued.add(nxt)


def _propagate_to_dependents(session, node_id: str):
    """노드의 상태가 바뀌었을 때 하류 Depends_On/Tests 노드들을 연쇄 재계산합니다."""
    _run_propagation(session, _dependent_targets(session, node_id), exclude={node_id})


def _recalc_single_node_status(session, target_id: str, allow_global: bool = True) -> bool:
    """
    Living TC 4-Stage Status Taxonomy에 따라 타겟 노드 1개의 상태를 들어오는 엣지/출발 노드 상태/체크리스트로 재계산합니다.
    - 수동 오버라이드(is_manual_override=True)가 설정된 노드는 사용자의 판단을 보존합니다.
    - RETURN 엣지는 집계에서 제외합니다. (TESTCASE 스펙 3.4)
    - allow_global=False: 연쇄 전파 워크리스트 도중 전역 노드를 만나면 전파 경계로 간주하여 중단합니다.
    반환값: 상태가 실제로 바뀌었는지 여부
    """
    # 관계 타입은 type(in_r)로 읽습니다. (엣지의 'type'은 속성이 아니라 Neo4j 관계 타입)
    query = """
    MATCH (target) WHERE elementId(target) = $target_id
    OPTIONAL MATCH (src)-[in_r]->(target)
    WHERE toUpper(type(in_r)) <> 'RETURN'
    WITH target, collect(CASE WHEN in_r IS NULL THEN NULL ELSE {
        edge_type: toUpper(type(in_r)),
        edge_status: coalesce(in_r.test_status, 'Untested'),
        src_status: coalesce(src.test_status, 'Untested'),
        src_is_global: coalesce(toLower(toString(src.is_global)), 'false') = 'true',
        is_badge_attachment: coalesce(toLower(toString(in_r.is_badge_attachment)), 'false') = 'true'
    } END) AS inputs
    RETURN target.test_status AS current_status,
           target.is_manual_override AS is_override,
           target.is_global AS is_global,
           target.checklist AS checklist,
           inputs
    """
    rec = session.run(query, target_id=target_id).single()
    if not rec:
        return False

    # 수동 고정(Manual Override)되어 있다면 자동 합성 스킵 (전파 중단)
    if rec["is_override"] in [True, "true", "True"]:
        return False

    is_global = rec.get("is_global")
    is_global_bool = str(is_global).lower() == "true"
    
    # 연쇄 전파 워크리스트 도중 전역 노드를 만나면 전파 경계로 간주하여 중단합니다 (allow_global=False)
    if is_global_bool and not allow_global:
        return False

    old_status = rec["current_status"]
    # neo4j Record와 테스트용 dict 모두 .get을 지원합니다. (checklist는 JSON 문자열로 저장되어 있어 복원 필요)
    checklist = deserialize_props_from_neo4j({"checklist": rec.get("checklist")}).get("checklist")
    new_status = compute_synthesized_status(
        old_status,
        rec["inputs"] or [],
        checklist=checklist,
        is_global=is_global_bool,
    )

    if new_status == old_status:
        return False
    update_query = """
    MATCH (target) WHERE elementId(target) = $target_id
    SET target.test_status = $new_status
    """
    session.run(update_query, target_id=target_id, new_status=new_status)
    return True


def _recalc_target_node_status(session, target_id: str, visited=None, propagate: bool = True):
    """
    엣지 생성/수정/삭제 후 호출되는 진입점: 타겟 노드를 재계산하고,
    상태가 변경되면 하류 DEPENDS_ON / TESTS 노드들로 연쇄 전파합니다. (propagate=False면 자기 자신만 갱신)
    visited 인자는 하위 호환을 위해 유지합니다. (전파는 워크리스트 + MAX_PROPAGATION_STEPS로 순환 보호)
    """
    changed = _recalc_single_node_status(session, target_id)
    if changed and propagate:
        _run_propagation(session, _dependent_targets(session, target_id))

def delete_node(session, node_id: str):
    check_query = """
    MATCH (n) WHERE elementId(n) = $id
    OPTIONAL MATCH (n)-[r]-(target)
    RETURN n.is_global AS is_global, count(r) AS rel_count
    """
    check_result = session.run(check_query, id=node_id).single()
    if check_result and check_result["is_global"] == 'true' and check_result["rel_count"] > 0:
        raise ValueError(f"현재 {check_result['rel_count']}개의 노드에서 배지로 사용 중입니다. 먼저 배지 연결을 해제하세요.")

    find_targets_query = """
    MATCH (n)-[r]->(target) WHERE elementId(n) = $id
    RETURN elementId(target) AS target_id
    """
    targets = [record["target_id"] for record in session.run(find_targets_query, id=node_id)]
    
    query = """
    MATCH (n) WHERE elementId(n) = $id
    DETACH DELETE n
    """
    session.run(query, id=node_id)
    
    for t_id in targets:
        _recalc_target_node_status(session, t_id)

def create_edge(session, edge_data: EdgeCreate) -> str:
    # 1. 셀프 루프, 의존성 순환 및 Contains/Has 계층 불변식 검사
    _check_dependency_cycle_and_self_loop(session, edge_data.source, edge_data.target, edge_data.type)
    _check_contains_hierarchy_invariants(session, edge_data.source, edge_data.target, edge_data.type)

    # 2. Return 엣지 가중치 0 보장 및 속성 정제
    clean_props = sanitize_edge_properties(edge_data.properties)
    if str(edge_data.type).upper() == "RETURN":
        clean_props["weight"] = 0

    query = f"""
    MATCH (source), (target)
    WHERE elementId(source) = $source_id AND elementId(target) = $target_id
    CREATE (source)-[r:`{edge_data.type}`]->(target)
    SET r += $properties,
        r.test_status = $test_status,
        r.action = $action
    RETURN elementId(r) as id
    """
    result = session.run(query, 
        source_id=edge_data.source,
        target_id=edge_data.target,
        test_status=edge_data.test_status,
        action=edge_data.action,
        properties=clean_props
    )
    record = result.single()
    if not record:
        raise ValueError(f"Source or target node not found")
    _recalc_target_node_status(session, edge_data.target)
    return record["id"]

def update_edge(session, edge_id: str, edge_data: EdgeUpdate) -> str:
    # 1. If edge type is updated to Depends_On or Tests, validate against cycles
    if getattr(edge_data, "type", None) is not None and str(edge_data.type).upper() in STATUS_DEPENDENT_EDGE_TYPES:
        rel_info = session.run(
            "MATCH (a)-[r]->(b) WHERE elementId(r) = $id RETURN elementId(a) AS source_id, elementId(b) AS target_id, type(r) AS rel_type",
            id=edge_id
        ).single()
        if rel_info and hasattr(rel_info, "get") and rel_info.get("source_id") and rel_info.get("target_id"):
            src_id = rel_info["source_id"]
            tgt_id = rel_info["target_id"]
            _check_dependency_cycle_and_self_loop(session, src_id, tgt_id, edge_data.type, exclude_edge_id=edge_id)

    set_clauses = []
    params = {"id": edge_id}
    
    clean_props = sanitize_edge_properties(edge_data.properties) if edge_data.properties is not None else None
    if getattr(edge_data, "type", None) is not None and str(edge_data.type).upper() == "RETURN":
        if clean_props is None:
            clean_props = {}
        clean_props["weight"] = 0

    if clean_props is not None:
        set_clauses.append("r += $properties")
        params["properties"] = clean_props
    if edge_data.test_status is not None:
        set_clauses.append("r.test_status = $test_status")
        params["test_status"] = edge_data.test_status
    if getattr(edge_data, "action", None) is not None or "action" in edge_data.model_fields_set:
        set_clauses.append("r.action = $action")
        params["action"] = edge_data.action
        
    set_query = "SET " + ", ".join(set_clauses) if set_clauses else ""
    
    new_id = edge_id
    if getattr(edge_data, "type", None) is not None:
        # 기존 관계 타입(type(r))과 요청된 타입이 동일하면 불필요한 삭제·재생성(ID 변경)을 생략하고 속성만 갱신합니다.
        type_check = session.run(
            "MATCH (a)-[r]->(b) WHERE elementId(r) = $id RETURN elementId(a) AS source_id, elementId(b) AS target_id, type(r) AS rel_type",
            id=edge_id
        ).single()
        existing_type = type_check.get("rel_type") if type_check and hasattr(type_check, "get") else None
        if not isinstance(existing_type, str) or existing_type.lower() != edge_data.type.lower():
            if (
                str(edge_data.type).upper() in CONTAINS_EDGE_TYPES
                and type_check
                and hasattr(type_check, "get")
                and type_check.get("source_id")
                and type_check.get("target_id")
            ):
                _check_dependency_cycle_and_self_loop(
                    session, type_check["source_id"], type_check["target_id"], edge_data.type, exclude_edge_id=edge_id
                )
                _check_contains_hierarchy_invariants(
                    session, type_check["source_id"], type_check["target_id"], edge_data.type, exclude_edge_id=edge_id
                )
            query = f"""
            MATCH (a)-[r]->(b) WHERE elementId(r) = $id
            CREATE (a)-[r2:`{edge_data.type}`]->(b)
            SET r2 = properties(r)
            {set_query.replace('r.', 'r2.').replace('r +=', 'r2 +=')}
            DELETE r
            RETURN elementId(r2) AS new_id, elementId(b) AS target_id
            """
            result = session.run(query, **params)
            record = result.single()
            if record:
                new_id = record["new_id"]
                _recalc_target_node_status(session, record["target_id"])
                return new_id
            return new_id
        
    if set_query:
        query = f"""
        MATCH ()-[r]->(target) WHERE elementId(r) = $id
        {set_query}
        RETURN elementId(r) AS new_id, elementId(target) AS target_id
        """
        result = session.run(query, **params)
        record = result.single()
        if record:
            new_id = record["new_id"]
            _recalc_target_node_status(session, record["target_id"])
            
    return new_id

def delete_edge(session, edge_id: str):
    query = """
    MATCH ()-[r]->(target) WHERE elementId(r) = $id
    WITH r, target, elementId(target) AS target_id
    DELETE r
    RETURN target_id
    """
    result = session.run(query, id=edge_id)
    record = result.single()
    if record:
        _recalc_target_node_status(session, record["target_id"])


def get_node_statuses(session) -> Dict[str, str]:
    """
    전체 노드의 {elementId: test_status} 스냅샷을 반환합니다.
    프론트엔드는 낙관적 전파로 화면을 먼저 갱신한 뒤, 이 값으로 서버(SSOT)의 연쇄 전파 결과와 재동기화합니다.
    (/api/graph 전체 재조회 + 레이아웃 재계산 없이 상태만 맞추기 위한 경량 엔드포인트)
    """
    result = session.run("MATCH (n) RETURN elementId(n) AS id, coalesce(n.test_status, 'Untested') AS test_status")
    return {rec["id"]: rec["test_status"] for rec in result}


# ─── Change Impact Ripple Highlight (TESTCASE 스펙 7 / AI_IMPLEMENTATION_SPEC 4.4) ─────
def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def mark_node_modified(session, node_id: str, note: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """기획/UI 변경이 발생한 노드를 수정 상태(is_modified=true)로 표시합니다. 노드가 없으면 None."""
    query = """
    MATCH (n) WHERE elementId(n) = $id
    SET n.is_modified = true,
        n.modified_note = $note,
        n.modified_at = $modified_at
    RETURN elementId(n) AS id, n.modified_note AS modified_note, n.modified_at AS modified_at
    """
    rec = session.run(query, id=node_id, note=(note or "").strip(), modified_at=_now_iso()).single()
    if not rec:
        return None
    return {"id": rec["id"], "is_modified": True, "modified_note": rec["modified_note"], "modified_at": rec["modified_at"]}


def acknowledge_node_modification(session, node_id: str) -> Optional[Dict[str, Any]]:
    """
    테스터가 변경 내역을 확인/재검증했음을 기록합니다 (is_modified=false).
    modified_note/modified_at은 이력으로 남기고, 확인 시각(acknowledged_at)을 추가로 기록합니다.
    """
    query = """
    MATCH (n) WHERE elementId(n) = $id
    SET n.is_modified = false,
        n.acknowledged_at = $acknowledged_at
    RETURN elementId(n) AS id, n.acknowledged_at AS acknowledged_at
    """
    rec = session.run(query, id=node_id, acknowledged_at=_now_iso()).single()
    if not rec:
        return None
    return {"id": rec["id"], "is_modified": False, "acknowledged_at": rec["acknowledged_at"]}


# ─── 노드(및 Contains 하위 구조) 복제 기능 ─────────────────────────────
CLONE_STRIP_PROP_KEYS = {
    "id", "name", "label", "aliases", "test_status",
    "description",
    "is_manual_override", "override_reason",
    "is_modified", "modified_note", "modified_at", "acknowledged_at",
    "x", "y", "layout_x", "layout_y", "is_collapsed",
}


def save_node_positions(
    session,
    positions: List[Any],
    reset: bool = False,
    node_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    루트 노드의 수동 배치 좌표(layout_x, layout_y) 및 컨테이너 접힘 상태(is_collapsed)를 Neo4j에 영속화합니다.
    - reset=True일 때는 저장된 layout_x, layout_y를 제거하여 다음 로드/정렬 시 ELK 계층 정렬을 따르도록 합니다.
    """
    reset_count = 0
    if reset:
        if node_ids:
            rec = session.run(
                """
                MATCH (n)
                WHERE elementId(n) IN $node_ids OR n.id IN $node_ids
                REMOVE n.layout_x, n.layout_y
                RETURN count(n) AS cnt
                """,
                node_ids=list(node_ids),
            ).single()
        else:
            rec = session.run(
                """
                MATCH (n)
                WHERE n.layout_x IS NOT NULL OR n.layout_y IS NOT NULL
                REMOVE n.layout_x, n.layout_y
                RETURN count(n) AS cnt
                """
            ).single()
        if rec and hasattr(rec, "get") and isinstance(rec.get("cnt"), int):
            reset_count = rec["cnt"]

    updated_count = 0
    if positions:
        batch_items = []
        for p in positions:
            p_id = p.get("id") if isinstance(p, dict) else getattr(p, "id", None)
            if not p_id:
                continue
            x_val = p.get("x") if isinstance(p, dict) else getattr(p, "x", None)
            y_val = p.get("y") if isinstance(p, dict) else getattr(p, "y", None)
            col_val = p.get("is_collapsed") if isinstance(p, dict) else getattr(p, "is_collapsed", None)
            batch_items.append({
                "id": str(p_id),
                "has_x": x_val is not None,
                "x": float(x_val) if x_val is not None else None,
                "has_y": y_val is not None,
                "y": float(y_val) if y_val is not None else None,
                "has_collapsed": col_val is not None,
                "is_collapsed": bool(col_val) if col_val is not None else None,
            })
        if batch_items:
            rec = session.run(
                """
                UNWIND $items AS item
                MATCH (n)
                WHERE elementId(n) = item.id OR n.id = item.id
                SET n.layout_x = CASE WHEN item.has_x THEN item.x ELSE n.layout_x END,
                    n.layout_y = CASE WHEN item.has_y THEN item.y ELSE n.layout_y END,
                    n.is_collapsed = CASE WHEN item.has_collapsed THEN item.is_collapsed ELSE n.is_collapsed END
                RETURN count(n) AS updated_count
                """,
                items=batch_items,
            ).single()
            if rec and hasattr(rec, "get") and isinstance(rec.get("updated_count"), int):
                updated_count = rec["updated_count"]

    return {
        "status": "success",
        "updated_count": updated_count,
        "reset_count": reset_count,
    }


def _normalize_clone_tag(tag: Optional[str]) -> str:
    """복제 태그 문자열을 정규화합니다. 빈 문자열, 공백, '#'만 입력된 경우 기본값 '#복사본'을 반환합니다."""
    clean = (tag or "").strip().lstrip("#").strip()
    return f"#{clean}" if clean else "#복사본"


def _apply_clone_tag(original_name: str, tag: Optional[str], existing_names: Set[str]) -> str:
    """
    원본 노드 이름에 복제 태그(기본값 '#복사본')를 적용하고 DB 내 중복 시 숫자 접미사(2, 3...)를 부여합니다.
    - 원본 이름의 마지막 '#...' 해시태그(공백 포함 '#일반 던전' 또는 붙여쓴 '#일반던전')가 있으면 새 태그로 치환하고, 없으면 끝에 ' {tag}'를 부착합니다.
    """
    norm_tag = _normalize_clone_tag(tag)
    orig = (original_name or "").strip()

    trailing_match = re.search(r"#[^#]+$", orig)
    if trailing_match:
        prefix = orig[:trailing_match.start()]
        sep = "" if (not prefix or prefix[-1].isspace()) else " "
        base_name = f"{prefix}{sep}{norm_tag}"
    else:
        base_name = f"{orig} {norm_tag}" if orig else norm_tag

    if base_name not in existing_names:
        existing_names.add(base_name)
        return base_name

    suffix = 2
    while f"{base_name}{suffix}" in existing_names:
        suffix += 1
    final_name = f"{base_name}{suffix}"
    existing_names.add(final_name)
    return final_name


def clone_node_with_children(session, node_id: str, tag: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    지정한 노드(root)와 직속 Contains/Has 자식 노드(비-전역), 그룹 내부 엣지, 글로벌 배지 연결 엣지를
    새 태그 이름으로 일괄 복제하고, 모든 테스트 상태(노드·체크리스트·엣지)를 'Untested'로 초기화합니다.
    외부 일반 화면/노드와의 Transition 등 외부 엣지는 복제하지 않습니다.
    """
    norm_tag = _normalize_clone_tag(tag)
    tag_alias = norm_tag.lstrip("#").strip()

    root_query = """
    MATCH (root)
    WHERE elementId(root) = $node_id OR root.id = $node_id OR root.name = $node_id
    WITH root,
         CASE
           WHEN elementId(root) = $node_id OR root.id = $node_id THEN 0
           ELSE 1
         END AS match_rank
    ORDER BY match_rank ASC
    RETURN elementId(root) AS id,
           labels(root)[0] AS label,
           root.name AS name,
           coalesce(root.aliases, []) AS aliases,
           root.description AS description,

           properties(root) AS properties
    LIMIT 1
    """
    root_rec = session.run(root_query, node_id=node_id).single()
    if not root_rec:
        return None

    root_id = root_rec["id"]

    children_query = """
    MATCH (root)-[r]->(child)
    WHERE elementId(root) = $root_id
      AND toUpper(type(r)) IN ['CONTAINS', 'HAS']
      AND coalesce(toLower(toString(child.is_global)), 'false') <> 'true'
    RETURN DISTINCT elementId(child) AS id,
           labels(child)[0] AS label,
           child.name AS name,
           coalesce(child.aliases, []) AS aliases,
           child.description AS description,

           properties(child) AS properties
    """
    children_recs = list(session.run(children_query, root_id=root_id))

    names_query = "MATCH (n) WHERE n.name IS NOT NULL RETURN n.name AS name"
    existing_names: Set[str] = {r["name"] for r in session.run(names_query) if r and r.get("name")}
    if root_rec.get("name"):
        existing_names.add(root_rec["name"])
    for c in children_recs:
        if c.get("name"):
            existing_names.add(c["name"])

    group_ids = [root_id] + [c["id"] for c in children_recs]
    edges_query = """
    MATCH (src)-[r]->(tgt)
    WHERE elementId(src) IN $group_ids OR elementId(tgt) IN $group_ids
    RETURN DISTINCT elementId(r) AS id,
           elementId(src) AS source_id,
           elementId(tgt) AS target_id,
           type(r) AS type,
           r.action AS action,
           properties(r) AS properties,
           coalesce(toLower(toString(src.is_global)), 'false') = 'true' AS source_is_global,
           coalesce(toLower(toString(tgt.is_global)), 'false') = 'true' AS target_is_global
    """
    edge_recs = list(session.run(edges_query, group_ids=group_ids))

    id_map: Dict[str, str] = {}
    cloned_node_ids: List[str] = []
    new_root_name = ""

    for idx_node, n_rec in enumerate([root_rec] + children_recs):
        orig_id = n_rec["id"]
        orig_label = n_rec.get("label") or "Node"
        if not re.match(IDENTIFIER_PATTERN, orig_label):
            orig_label = "Node"

        new_name = _apply_clone_tag(n_rec.get("name") or orig_id, norm_tag, existing_names)
        if idx_node == 0:
            new_root_name = new_name

        orig_aliases = [str(a) for a in (n_rec.get("aliases") or []) if a is not None]
        if tag_alias and not any(str(a).lstrip("#").strip().lower() == tag_alias.lower() for a in orig_aliases):
            orig_aliases.append(tag_alias)

        raw_props = deserialize_props_from_neo4j(dict(n_rec.get("properties") or {}))
        description = n_rec.get("description") if n_rec.get("description") is not None else raw_props.get("description")


        clean_props = {k: v for k, v in raw_props.items() if k not in CLONE_STRIP_PROP_KEYS}
        if "checklist" in clean_props and isinstance(clean_props["checklist"], list):
            reset_checklist = []
            for idx_chk, item in enumerate(clean_props["checklist"]):
                if isinstance(item, dict):
                    new_item = {
                        "id": item.get("id") or f"chk_{idx_chk + 1}",
                        "text": str(item.get("text") or ""),
                        "status": "Untested",
                    }
                    if "category" in item:
                        new_item["category"] = item["category"]
                    reset_checklist.append(new_item)
            clean_props["checklist"] = reset_checklist

        create_node_query = f"""
        CREATE (n:`{orig_label}`)
        SET n += $properties,
            n.name = $name,
            n.aliases = $aliases,
            n.description = $description,
    
            n.test_status = 'Untested',
            n.is_manual_override = false,
            n.override_reason = null
        RETURN elementId(n) AS id
        """
        created_rec = session.run(
            create_node_query,
            name=new_name,
            aliases=orig_aliases,
            description=description,

            properties=serialize_props_for_neo4j(clean_props),
        ).single()
        new_id = created_rec["id"]
        id_map[orig_id] = new_id
        cloned_node_ids.append(new_id)

    cloned_edge_ids: List[str] = []
    for e_rec in edge_recs:
        src_id = e_rec["source_id"]
        tgt_id = e_rec["target_id"]
        src_in_group = src_id in id_map
        tgt_in_group = tgt_id in id_map
        src_is_global = str(e_rec.get("source_is_global")).lower() == "true"
        tgt_is_global = str(e_rec.get("target_is_global")).lower() == "true"

        if src_in_group and tgt_in_group:
            new_src, new_tgt = id_map[src_id], id_map[tgt_id]
        elif src_in_group and not tgt_in_group and tgt_is_global:
            new_src, new_tgt = id_map[src_id], tgt_id
        elif tgt_in_group and not src_in_group and src_is_global:
            new_src, new_tgt = src_id, id_map[tgt_id]
        else:
            # 외부 일반 화면/노드와의 Transition 등 외부 엣지는 복제 제외
            continue

        edge_type = e_rec.get("type") or "Transition"
        if not re.match(IDENTIFIER_PATTERN, edge_type):
            edge_type = "Transition"

        raw_edge_props = dict(e_rec.get("properties") or {})
        clean_edge_props = sanitize_edge_properties(raw_edge_props)

        create_edge_query = f"""
        MATCH (source), (target)
        WHERE elementId(source) = $source_id AND elementId(target) = $target_id
        CREATE (source)-[r:`{edge_type}`]->(target)
        SET r += $properties,
            r.action = $action,
            r.test_status = 'Untested'
        RETURN elementId(r) AS id
        """
        created_edge = session.run(
            create_edge_query,
            source_id=new_src,
            target_id=new_tgt,
            action=e_rec.get("action"),
            properties=clean_edge_props,
        ).single()
        if created_edge and created_edge.get("id"):
            cloned_edge_ids.append(created_edge["id"])

    return {
        "cloned_root_id": id_map[root_id],
        "cloned_node_ids": cloned_node_ids,
        "cloned_edge_ids": cloned_edge_ids,
        "name": new_root_name,
    }


def get_impact_nodes(session, global_node_id: str) -> dict:
    """Return all nodes connected to a global node and their edge info.
    
    Used by the Impact Overlay feature to show which nodes are affected
    by a cross-cutting concern (e.g. language, sound settings).
    """
    query = """
    MATCH (global) WHERE elementId(global) = $id
    OPTIONAL MATCH (n)-[r]-(global)
    WHERE n <> global
    RETURN elementId(n) AS connected_id,
           n.name AS name,
           labels(n)[0] AS label,
           coalesce(n.test_status, 'Untested') AS test_status,
           type(r) AS edge_type,
           elementId(r) AS edge_id,
           coalesce(r.test_status, 'Untested') AS edge_test_status,
           CASE WHEN startNode(r) = n THEN 'outgoing' ELSE 'incoming' END AS direction
    """
    result = session.run(query, id=global_node_id)
    
    connected = []
    stats = {"Passed": 0, "Failed": 0, "Untested": 0}
    
    for record in result:
        if record["connected_id"] is None:
            continue
        node_status = record["test_status"]
        stats[node_status] = stats.get(node_status, 0) + 1
        connected.append({
            "id": record["connected_id"],
            "name": record["name"],
            "label": record["label"],
            "test_status": node_status,
            "edge_type": record["edge_type"],
            "edge_id": record["edge_id"],
            "edge_test_status": record["edge_test_status"],
            "direction": record["direction"]
        })
    
    return {
        "global_node_id": global_node_id,
        "connected_nodes": connected,
        "total": len(connected),
        "stats": stats
    }

def delete_alias(session, alias_name: str):
    """모든 노드에서 해당 별칭을 대소문자 무시(case-insensitive)로 검색하여 삭제합니다."""
    clean_alias = alias_name.strip()
    query = """
    MATCH (n) WHERE any(a IN n.aliases WHERE toLower(a) = toLower($alias_name))
    SET n.aliases = [a IN n.aliases WHERE toLower(a) <> toLower($alias_name)]
    """
    session.run(query, alias_name=clean_alias)

def rename_alias(session, old_alias: str, new_alias: str):
    """모든 노드에서 old_alias를 대소문자 무시로 검색하여 new_alias로 치환하며, 새 별칭의 대소문자를 보존합니다."""
    clean_old = old_alias.strip()
    clean_new = new_alias.strip()
    query = """
    MATCH (n) WHERE any(a IN n.aliases WHERE toLower(a) = toLower($old_alias))
    WITH n,
         [a IN n.aliases WHERE toLower(a) <> toLower($old_alias)] AS without_old,
         any(a IN n.aliases WHERE toLower(a) = toLower($new_alias)) AS has_new
    SET n.aliases = CASE
        WHEN has_new THEN without_old
        ELSE [a IN n.aliases | CASE WHEN toLower(a) = toLower($old_alias) THEN $new_alias ELSE a END]
    END
    """
    session.run(query, old_alias=clean_old, new_alias=clean_new)


def find_root_cause_bfs(session, target_id: str, target_name: str) -> Optional[RootCauseInfo]:
    """
    결함 원인 역추적(Root Cause Tracing, AI_IMPLEMENTATION_SPEC 3.3):
    target_id로부터 역방향(Incoming, Return 복귀선 제외) BFS로 최단 결함 경로를 결정론적으로 탐색합니다.
    - Flow 엣지(Transition, Contains 등)는 엣지 자체 상태(edge_status)로만 판정합니다 (출발 노드 상태 무시).
    - 의존성 엣지(Depends_On, Tests)는 출발 노드(src_status) 또는 엣지 상태가 Failed/Blocked일 때 전파로 간주합니다.
    - 탐색 큐는 홉 수(BFS 계층) 및 노드 이름 오름차순으로 결정론적으로 정렬됩니다.
    """
    incoming_query = """
    MATCH (src)-[r]->(target)
    WHERE elementId(target) = $curr_id
      AND toUpper(type(r)) <> 'RETURN'
    RETURN elementId(src) AS src_id,
           src.name AS src_name,
           coalesce(src.test_status, 'Untested') AS src_status,
           elementId(r) AS edge_id,
           toUpper(type(r)) AS edge_type,
           coalesce(r.test_status, 'Untested') AS edge_status,
           r.action AS edge_action
    ORDER BY src.name ASC, elementId(r) ASC
    """

    queue = collections.deque([(target_id, target_name, [target_name], 0)])
    visited = {target_id}

    while queue:
        curr_id, curr_name, path, depth = queue.popleft()
        if depth >= 10:
            continue

        recs = list(session.run(incoming_query, curr_id=curr_id))
        causal_edges = []
        for rec in recs:
            edge_type = rec["edge_type"]
            edge_status = rec["edge_status"]
            src_status = rec["src_status"]

            # 도메인 인과 판정 규칙:
            # - Depends_On, Tests: 출발 노드 또는 엣지가 Failed/Blocked
            # - Flow 엣지(Transition 등): 엣지 자체만 Failed/Blocked (출발 화면 상태와 무관)
            if edge_type in STATUS_DEPENDENT_EDGE_TYPES:
                is_causal = (src_status in FAIL_OR_BLOCK) or (edge_status in FAIL_OR_BLOCK)
            else:
                is_causal = (edge_status in FAIL_OR_BLOCK)

            if is_causal:
                causal_edges.append(rec)

        if not causal_edges:
            # 타겟 노드가 아닌 상류 노드에 도달했으나 더 이상 원인 간선이 없는 경우 = 최초 결함 근원지
            if curr_id != target_id:
                return RootCauseInfo(
                    origin_node_id=curr_id,
                    origin_node_name=curr_name,
                    reason=f"선행 노드 '{curr_name}'에서 결함(Failed) 발생",
                    path=path
                )
        else:
            for rec in causal_edges:
                src_id = rec["src_id"]
                src_name = rec["src_name"]
                edge_status = rec["edge_status"]
                edge_type = rec["edge_type"]
                new_path = [src_name] + path

                # Flow 전환 엣지 자체가 실패한 경우 해당 액션이 원인이므로 최단 경로로 즉시 반환
                if edge_type not in STATUS_DEPENDENT_EDGE_TYPES and edge_status == "Failed":
                    action_label = rec.get("edge_action") or edge_type
                    return RootCauseInfo(
                        origin_node_id=src_id,
                        origin_node_name=src_name,
                        reason=f"전환 엣지 '{action_label}'에서 결함(Failed) 발생",
                        path=new_path
                    )

                if src_id not in visited:
                    visited.add(src_id)
                    queue.append((src_id, src_name, new_path, depth + 1))

    return None


# ─── QA Copilot Service Functions (Phase 1) ─────────────────────────

def get_node_status_summary(session, query_str: str) -> Optional[NodeStatusSummary]:
    """
    특정 노드의 상태, 수동 오버라이드 여부, 비고, 들어오는 엣지 분포,
    그리고 차단(Blocked) 상태일 경우의 최초 원인(Root Cause)을 상세 분석하여 반환합니다.
    """
    find_query = """
    MATCH (n)
    WHERE elementId(n) = $q OR toLower(n.name) = toLower($q) OR toLower(n.name) CONTAINS toLower($q)
    WITH n,
         CASE
           WHEN elementId(n) = $q THEN 0
           WHEN toLower(n.name) = toLower($q) THEN 1
           ELSE 2
         END AS match_rank
    ORDER BY match_rank ASC, size(coalesce(n.name, '')) ASC, coalesce(n.name, '') ASC
    RETURN elementId(n) AS id, labels(n)[0] AS label, n.name AS name,
           n.domain AS domain,
           coalesce(n.test_status, 'Untested') AS test_status,
           coalesce(n.is_manual_override, false) AS is_manual_override,
           n.override_reason AS override_reason,
           n.description AS description

    LIMIT 1
    """
    rec = session.run(find_query, q=query_str.strip()).single()
    if not rec:
        return None
    
    node_id = rec["id"]
    test_status = rec["test_status"]
    
    # 들어오는 엣지 분포 집계 (Return 복귀선 제외, Depends_On/Tests는 선행 노드 상태 기준)
    incoming_query = """
    MATCH (src)-[r]->(n)
    WHERE elementId(n) = $id AND toUpper(type(r)) <> 'RETURN'
    RETURN CASE WHEN toUpper(type(r)) IN ['DEPENDS_ON', 'TESTS']
                THEN coalesce(src.test_status, 'Untested')
                ELSE coalesce(r.test_status, 'Untested')
           END AS status, count(r) AS count
    """
    in_recs = session.run(incoming_query, id=node_id)
    incoming_statuses = {r["status"]: r["count"] for r in in_recs}
    
    root_cause_info = None
    if test_status in ["Blocked", "Failed"]:
        root_cause_info = find_root_cause_bfs(session, node_id, rec["name"])
            
    is_override_bool = bool(rec["is_manual_override"] in [True, "true", "True"])
    
    return NodeStatusSummary(
        id=node_id,
        name=rec["name"],
        label=rec["label"],
        domain=rec.get("domain") if hasattr(rec, "get") else None,
        test_status=test_status,
        is_manual_override=is_override_bool,
        override_reason=rec["override_reason"],
        description=rec["description"],

        root_cause=root_cause_info,
        incoming_statuses=incoming_statuses
    )


def get_impact_scope(session, query_str: str) -> Optional[ImpactScopeResponse]:
    """
    특정 기능/노드가 변경되었을 때, 하류(downstream) 방향으로 영향을 받는 모든 노드와 엣지를 NetworkX로 추출하여
    회귀 테스트(Regression Test) 추천 범위를 산출합니다.
    """
    # 1. 대상 노드 찾기
    find_query = """
    MATCH (n)
    WHERE elementId(n) = $q OR toLower(n.name) = toLower($q) OR toLower(n.name) CONTAINS toLower($q)
    WITH n,
         CASE
           WHEN elementId(n) = $q THEN 0
           WHEN toLower(n.name) = toLower($q) THEN 1
           ELSE 2
         END AS match_rank
    ORDER BY match_rank ASC, size(coalesce(n.name, '')) ASC, coalesce(n.name, '') ASC
    RETURN elementId(n) AS id, n.name AS name
    LIMIT 1
    """
    start_rec = session.run(find_query, q=query_str.strip()).single()
    if not start_rec:
        return None
    
    start_id = start_rec["id"]
    start_name = start_rec["name"]
    
    # 2. 전체 그래프 NetworkX로 로드
    G = fetch_graph_from_neo4j(session)
    if start_id not in G:
        return ImpactScopeResponse(
            changed_node_id=start_id,
            changed_node_name=start_name,
            impacted_nodes=[],
            impacted_edges=[],
            total_impacted_nodes=0,
            recommended_regression_scope=[]
        )
    
    # 3. 하류 도달 가능한 노드들 (descendants)
    # Return(복귀) 엣지는 상태 전파 OFF(가중치 0)이므로 영향 범위 탐색에서도 제외합니다. (TESTCASE 스펙 3.4)
    G_forward = nx.MultiDiGraph()
    G_forward.add_nodes_from(G.nodes(data=True))
    G_forward.add_edges_from(
        (u, v, k, d) for u, v, k, d in G.edges(keys=True, data=True)
        if str(d.get("type", "")).upper() != "RETURN"
    )
    descendants = nx.descendants(G_forward, start_id)
    impacted_node_ids = set(descendants)
    
    impacted_nodes = []
    recommended_scope = []
    
    for nid in impacted_node_ids:
        ndata = G.nodes[nid]
        lbl = ndata.get("label", "Node")
        nname = ndata.get("name", nid)
        status = ndata.get("test_status", "Untested")
        impacted_nodes.append({
            "id": nid,
            "name": nname,
            "label": lbl,
            "test_status": status
        })
        if lbl in ["Screen", "Feature", "Popup", "Content", "System", "Data", "Component", "TestCase"]:
            recommended_scope.append(f"[{lbl}] {nname}")
            
    # 도달 가능한 서브그래프의 엣지들
    impacted_edges = []
    all_sub_nodes = impacted_node_ids | {start_id}
    for u, v, k, edata in G.edges(data=True, keys=True):
        if u in all_sub_nodes and v in all_sub_nodes:
            impacted_edges.append({
                "id": edata.get("id", k),
                "source": u,
                "target": v,
                "type": edata.get("type", "RELATED")
            })
            
    return ImpactScopeResponse(
        changed_node_id=start_id,
        changed_node_name=start_name,
        impacted_nodes=impacted_nodes,
        impacted_edges=impacted_edges,
        total_impacted_nodes=len(impacted_nodes),
        recommended_regression_scope=recommended_scope
    )


def audit_cross_cutting(
    session,
    aspect: str,
    scope_root_id: Optional[str] = None,
    domain: Optional[str] = None,
) -> CrossCuttingAuditResponse:
    """
    다국어(i18n), 화면비(Aspect Ratio), 사운드 등 전체 UI 전반에 걸친 횡단 관심사(Cross-cutting Concerns)가
    각 Screen/Feature에 누락 없이 매핑되어 있는지 전수 감사(Audit)하여 사각지대(Gap)를 찾아냅니다.
    scope_root_id가 주어지면 해당 루트 화면/컨테이너 및 그 하위 Contains/Has 자식 노드 범위로 한정합니다.
    domain이 주어지면 해당 도메인(properties.domain)에 속한 노드로 감사 대상을 한정합니다.
    """
    aspect_lower = aspect.lower().strip()
    i18n_synonyms = {"다국어", "localization", "i18n", "l10n"}
    aspect_keywords = (i18n_synonyms | {aspect_lower}) if aspect_lower in i18n_synonyms else {aspect_lower}
    domain_lower = (domain or "").strip().lower()
    
    # 1. 감사의 대상이 되는 비-글로벌 노드들 (scope_root_id가 있으면 해당 루트 및 Contains/Has 자식만)
    if scope_root_id and scope_root_id.strip():
        nodes_query = """
        MATCH (root)
        WHERE elementId(root) = $scope_root_id OR root.id = $scope_root_id OR toLower(root.name) = toLower($scope_root_id)
        OPTIONAL MATCH (root)-[r]->(child)
        WHERE toUpper(type(r)) IN ['CONTAINS', 'HAS']
        WITH collect(DISTINCT root) + collect(DISTINCT child) AS scoped_nodes
        UNWIND scoped_nodes AS n
        WITH DISTINCT n
        WHERE n IS NOT NULL AND coalesce(n.is_global, 'false') <> 'true'
        RETURN elementId(n) AS id, labels(n)[0] AS label, n.name AS name, n.aliases AS aliases, n.checklist AS checklist, n.domain AS domain
        """
        records = list(session.run(nodes_query, scope_root_id=scope_root_id.strip()))
    else:
        nodes_query = """
        MATCH (n)
        WHERE coalesce(n.is_global, 'false') <> 'true'
        RETURN elementId(n) AS id, labels(n)[0] AS label, n.name AS name, n.aliases AS aliases, n.checklist AS checklist, n.domain AS domain
        """
        records = list(session.run(nodes_query))

    if domain_lower:
        records = [
            r for r in records
            if str((r.get("domain") if hasattr(r, "get") else None) or "").strip().lower() == domain_lower
        ]
    
    # 2. aspect 키워드와 매칭되는 글로벌 노드 ID들 조회
    global_query = """
    MATCH (g)
    WHERE g.is_global = 'true'
    RETURN elementId(g) AS id, g.name AS name, g.aliases AS aliases
    """
    global_recs = list(session.run(global_query))
    matched_global_ids = set()
    for g in global_recs:
        g_name = (g["name"] or "").lower()
        g_aliases = [str(a).lower() for a in (g["aliases"] or [])]
        if any(kw in g_name or any(kw in a for a in g_aliases) for kw in aspect_keywords):
            matched_global_ids.add(g["id"])
            
    # 3. 글로벌 뱃지와 노드 간의 연결(Edge) 조회
    connected_to_matched_globals = set()
    if matched_global_ids:
        edge_query = """
        MATCH (n)-[r]-(g)
        WHERE elementId(g) IN $g_ids
        RETURN DISTINCT elementId(n) AS target_id
        """
        for r in session.run(edge_query, g_ids=list(matched_global_ids)):
            connected_to_matched_globals.add(r["target_id"])
            
    covered_nodes = []
    missing_nodes = []
    
    for r in records:
        nid = r["id"]
        nname = r["name"]
        nlabel = r["label"]
        naliases = [str(a).lower() for a in (r["aliases"] or [])]
        raw_checklist = r["checklist"] if "checklist" in r.keys() else None
        parsed_checklist = deserialize_props_from_neo4j({"checklist": raw_checklist}).get("checklist")
        checklist_texts = [
            str(item.get("text", "") if isinstance(item, dict) else item).lower()
            for item in (parsed_checklist if isinstance(parsed_checklist, list) else [])
        ]
        
        # 判定: 1) alias/name에 aspect 포함, 2) B안 내부 체크리스트 항목에 포함, 또는 3) matched global 노드와 연결됨
        has_aspect_in_alias = any(
            any(kw in a for a in naliases) or (kw in (nname or "").lower())
            for kw in aspect_keywords
        )
        has_aspect_in_checklist = any(
            any(kw in t for t in checklist_texts)
            for kw in aspect_keywords
        )
        is_connected_to_global = nid in connected_to_matched_globals
        
        node_domain = r.get("domain") if hasattr(r, "get") else None
        node_info = {"id": nid, "name": nname, "label": nlabel}
        if node_domain:
            node_info["domain"] = node_domain
        if has_aspect_in_alias or has_aspect_in_checklist or is_connected_to_global:
            covered_nodes.append(node_info)
        else:
            missing_nodes.append(node_info)
            
    total = len(records)
    rate = (len(covered_nodes) / total * 100) if total > 0 else 0.0
    
    if len(missing_nodes) == 0:
        gap_summary = f"전체 {total}개 화면/기능 노드 모두에 '{aspect}' 대응이 완벽히 매핑되어 있습니다. (커버리지 100%)"
    else:
        missing_names = ", ".join([f"[{n['label']}] {n['name']}" for n in missing_nodes[:5]])
        if len(missing_nodes) > 5:
            missing_names += f" 외 {len(missing_nodes) - 5}개"
        gap_summary = f"전체 {total}개 중 {len(covered_nodes)}개 적용 완료 ({rate:.1f}%), {len(missing_nodes)}개 누락: {missing_names}"
        
    return CrossCuttingAuditResponse(
        aspect_queried=aspect,
        total_screens_features=total,
        covered_nodes=covered_nodes,
        missing_nodes=missing_nodes,
        coverage_rate=round(rate, 1),
        gap_summary=gap_summary
    )


def get_next_test_targets(session, domain: Optional[str] = None) -> List[NextTestTarget]:
    """
    선행 조건(Incoming Edges)이 모두 Passed되어 지금 즉시 검증을 시작할 수 있는 Untested 노드들을 찾아 추천합니다.
    Return(복귀) 엣지는 선행 조건에서 제외하며, Depends_On/Tests 엣지는 선행 노드의 test_status를 기준으로 판정합니다.
    domain이 지정되면 해당 도메인(properties.domain) 노드로만 추천 대상을 한정합니다.
    """
    query = """
    MATCH (n)
    WHERE coalesce(toLower(toString(n.is_global)), 'false') <> 'true'
      AND coalesce(n.test_status, 'Untested') = 'Untested'
    OPTIONAL MATCH (src)-[r]->(n)
    WHERE toUpper(type(r)) <> 'RETURN'
      AND coalesce(toLower(toString(src.is_global)), 'false') <> 'true'
      AND coalesce(toLower(toString(r.is_badge_attachment)), 'false') <> 'true'
    WITH n, collect(CASE WHEN r IS NOT NULL THEN {
        status: CASE
            WHEN toUpper(type(r)) IN ['DEPENDS_ON', 'TESTS'] AND NOT coalesce(r.test_status, 'Untested') IN ['Failed', 'Blocked']
            THEN coalesce(src.test_status, 'Untested')
            ELSE coalesce(r.test_status, 'Untested')
        END,
        src_name: coalesce(src.name, elementId(src))
    } END) AS incoming_edges
    RETURN elementId(n) AS id, labels(n)[0] AS label, n.name AS name, n.domain AS domain,
           [edge IN incoming_edges WHERE edge IS NOT NULL] AS clean_edges
    """
    records = list(session.run(query))
    domain_lower = (domain or "").strip().lower()
    if domain_lower:
        records = [
            r for r in records
            if str((r.get("domain") if hasattr(r, "get") else None) or "").strip().lower() == domain_lower
        ]
    targets = []
    
    for r in records:
        clean_edges = r["clean_edges"]
        
        # 선행 조건 충족 여부:
        # 1) 들어오는 엣지가 없거나(진입점 노드)
        # 2) 들어오는 모든 엣지가 'Passed'인 경우
        if len(clean_edges) == 0:
            met = True
            reasons = ["진입점 노드 (선행 의존성 없음, 즉시 테스트 가능)"]
        elif all(e["status"] == "Passed" for e in clean_edges):
            met = True
            reasons = [f"모든 선행 조건({len(clean_edges)}개) 검증 완료(Passed)"]
        else:
            met = False
            unmet = [f"선행 '{e['src_name']}' 상태: {e['status']}" for e in clean_edges if e["status"] != "Passed"]
            reasons = unmet
            
        targets.append(NextTestTarget(
            id=r["id"],
            name=r["name"],
            label=r["label"],
            domain=r.get("domain") if hasattr(r, "get") else None,
            incoming_requirements_met=met,
            untested_reasons=reasons
        ))
        
    # 선행 조건 충족된 노드를 우선 정렬
    targets.sort(key=lambda t: (not t.incoming_requirements_met, t.name))
    return targets


def get_node_full_details(session, query_str: str) -> Optional[Dict[str, Any]]:
    """
    특정 노드의 전체 프로퍼티(전역 여부 is_global, 체크리스트 checklist 등),
    부모/자식 계층, 그리고 연결된 모든 진입(Incoming)/진출(Outgoing) 엣지를 상세 조회합니다.
    (MCP_NODE_INSPECTION_TOOL_SPEC 3.1 & 4.1)
    """
    q = (query_str or "").strip()
    if not q:
        return None

    find_query = """
    MATCH (n)
    WHERE elementId(n) = $q
       OR n.id = $q
       OR toLower(n.name) = toLower($q)
       OR ANY(a IN coalesce(n.aliases, []) WHERE toLower(toString(a)) = toLower($q))
       OR toLower(n.name) CONTAINS toLower($q)
       OR ANY(a IN coalesce(n.aliases, []) WHERE toLower(toString(a)) CONTAINS toLower($q))
    WITH n,
         CASE
           WHEN elementId(n) = $q OR n.id = $q THEN 0
           WHEN toLower(n.name) = toLower($q) THEN 1
           WHEN ANY(a IN coalesce(n.aliases, []) WHERE toLower(toString(a)) = toLower($q)) THEN 2
           WHEN toLower(n.name) CONTAINS toLower($q) THEN 3
           ELSE 4
         END AS match_rank
    ORDER BY match_rank ASC, size(coalesce(n.name, '')) ASC, coalesce(n.name, '') ASC
    LIMIT 1
    RETURN elementId(n) AS id,
           labels(n)[0] AS label,
           n.name AS name,
           coalesce(n.aliases, []) AS aliases,
           coalesce(n.test_status, 'Untested') AS test_status,
           properties(n) AS properties
    """
    rec = session.run(find_query, q=q).single()
    if not rec:
        return None

    node_id = rec["id"]
    props = deserialize_props_from_neo4j(dict(rec["properties"] or {}))
    is_global = str(props.get("is_global", "false")).lower() == "true"
    checklist = props.get("checklist") if isinstance(props.get("checklist"), list) else []

    in_query = """
    MATCH (src)-[r]->(n)
    WHERE elementId(n) = $id
    RETURN elementId(r) AS id,
           type(r) AS type,
           coalesce(r.test_status, 'Untested') AS test_status,
           r.action AS action,
           properties(r) AS properties,
           elementId(src) AS source_id,
           coalesce(src.name, elementId(src)) AS source_name,
           labels(src)[0] AS source_label,
           coalesce(src.test_status, 'Untested') AS source_status
    """
    incoming_edges = []
    for r in session.run(in_query, id=node_id):
        raw_e_props = deserialize_props_from_neo4j(dict(r["properties"] or {}))
        incoming_edges.append({
            "id": r["id"],
            "type": _normalize_string(r["type"]),
            "test_status": r["test_status"],
            "action": r["action"],
            "properties": sanitize_edge_properties(raw_e_props),
            "source_id": r["source_id"],
            "source_name": r["source_name"],
            "source_label": r["source_label"] or "Node",
            "source_status": r["source_status"],
        })

    out_query = """
    MATCH (n)-[r]->(tgt)
    WHERE elementId(n) = $id
    RETURN elementId(r) AS id,
           type(r) AS type,
           coalesce(r.test_status, 'Untested') AS test_status,
           r.action AS action,
           properties(r) AS properties,
           elementId(tgt) AS target_id,
           coalesce(tgt.name, elementId(tgt)) AS target_name,
           labels(tgt)[0] AS target_label,
           coalesce(tgt.test_status, 'Untested') AS target_status
    """
    outgoing_edges = []
    for r in session.run(out_query, id=node_id):
        raw_e_props = deserialize_props_from_neo4j(dict(r["properties"] or {}))
        outgoing_edges.append({
            "id": r["id"],
            "type": _normalize_string(r["type"]),
            "test_status": r["test_status"],
            "action": r["action"],
            "properties": sanitize_edge_properties(raw_e_props),
            "target_id": r["target_id"],
            "target_name": r["target_name"],
            "target_label": r["target_label"] or "Node",
            "target_status": r["target_status"],
        })

    parent = None
    for e in incoming_edges:
        if str(e["type"]).lower() in ("contains", "has"):
            parent = {
                "id": e["source_id"],
                "name": e["source_name"],
                "label": e["source_label"],
                "test_status": e["source_status"],
            }
            break

    children = [
        {
            "id": e["target_id"],
            "name": e["target_name"],
            "label": e["target_label"],
            "test_status": e["target_status"],
        }
        for e in outgoing_edges
        if str(e["type"]).lower() in ("contains", "has")
    ]

    return {
        "id": node_id,
        "label": rec["label"] or "Node",
        "name": rec["name"] or node_id,
        "domain": props.get("domain"),
        "aliases": [str(a) for a in (rec["aliases"] or []) if a is not None],
        "test_status": rec["test_status"] or "Untested",
        "is_global": is_global,
        "description": props.get("description"),

        "is_manual_override": str(props.get("is_manual_override", "false")).lower() == "true",
        "override_reason": props.get("override_reason"),
        "is_modified": str(props.get("is_modified", "false")).lower() == "true",
        "modified_note": props.get("modified_note"),
        "checklist": checklist,
        "properties": sanitize_node_properties(props),
        "parent": parent,
        "children": children,
        "incoming_edges": incoming_edges,
        "outgoing_edges": outgoing_edges,
    }


# ─── Unique Node Reference Resolution & Batch Operations (MCP Bulk Workflows) ─

ELEMENT_ID_PATTERN = re.compile(r"^\d+:[0-9a-fA-F-]+:\d+$")


def _format_candidate_context(m: Dict[str, Any]) -> str:
    """동명 후보 노드를 사용자가 즉시 식별할 수 있도록 '[라벨] 부모 > 이름 [도메인]' 형태로 포맷합니다."""
    lbl = m.get("label") or "Node"
    name = m.get("name") or m.get("id")
    parent_name = (m.get("parent_name") or "").strip()
    domain_name = (m.get("domain") or "").strip()
    display_path = f"{parent_name} > {name}" if parent_name else str(name)
    dom_tag = f" [도메인: {domain_name}]" if domain_name else ""
    return f"[{lbl}] {display_path}{dom_tag} (id: {m.get('id')})"


def resolve_unique_node_id(session, node_ref: str, allow_mock_passthrough: bool = False) -> str:
    """
    elementId, legacy n.id, 단일 노드명, 또는 스코프 경로('부모명 > 자식명', '도메인:노드명')를 실제 Neo4j elementId로 해석합니다.
    - 일치하는 노드가 없으면 LookupError를 발생시킵니다.
    - 동명 후보가 2개 이상이면 모호성 방지를 위해 ValueError로 소속 부모/도메인 및 후보 ID를 안내합니다.
    - allow_mock_passthrough=True인 경우 단위 테스트의 비정형 Mock 세션(matches 리스트 미반환)에서는 원본 문자열을 통과시킵니다.
    """
    ref = (node_ref or "").strip()
    if not ref:
        raise ValueError("노드 식별자가 비어 있습니다.")

    parent_hint: Optional[str] = None
    parent_leaf: Optional[str] = None
    if ">" in ref:
        parts = [p.strip() for p in ref.split(">", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            parent_hint, parent_leaf = parts[0], parts[1]

    domain_hint: Optional[str] = None
    domain_leaf: Optional[str] = None
    if ":" in ref and not ELEMENT_ID_PATTERN.match(ref) and parent_hint is None:
        d_parts = [p.strip() for p in ref.split(":", 1)]
        if len(d_parts) == 2 and d_parts[0] and d_parts[1]:
            domain_hint, domain_leaf = d_parts[0], d_parts[1]

    lookup_query = """
    OPTIONAL MATCH (n)
    OPTIONAL MATCH (p)-[pr]->(n)
    WHERE toUpper(type(pr)) IN ['CONTAINS', 'HAS']
      AND coalesce(toLower(toString(p.is_global)), 'false') <> 'true'
    WITH n, head(collect(p)) AS parent
    WHERE n IS NOT NULL AND (
        elementId(n) = $ref
        OR n.id = $ref
        OR toLower(n.name) = toLower($ref)
        OR ($parent_hint IS NOT NULL AND parent IS NOT NULL AND toLower(parent.name) = toLower($parent_hint) AND toLower(n.name) = toLower($parent_leaf))
        OR ($domain_hint IS NOT NULL AND toLower(trim(coalesce(toString(n.domain), ''))) = toLower($domain_hint) AND toLower(n.name) = toLower($domain_leaf))
    )
    RETURN collect(CASE WHEN n IS NULL THEN NULL ELSE {
        id: elementId(n),
        name: n.name,
        label: labels(n)[0],
        domain: n.domain,
        parent_name: CASE WHEN parent IS NOT NULL THEN parent.name ELSE null END,
        exact_id: (elementId(n) = $ref OR n.id = $ref),
        exact_scoped: (
            ($parent_hint IS NOT NULL AND parent IS NOT NULL AND toLower(parent.name) = toLower($parent_hint) AND toLower(n.name) = toLower($parent_leaf))
            OR ($domain_hint IS NOT NULL AND toLower(trim(coalesce(toString(n.domain), ''))) = toLower($domain_hint) AND toLower(n.name) = toLower($domain_leaf))
        ),
        exact_case: (n.name = $ref)
    } END) AS matches
    """
    rec = session.run(
        lookup_query,
        ref=ref,
        parent_hint=parent_hint,
        parent_leaf=parent_leaf,
        domain_hint=domain_hint,
        domain_leaf=domain_leaf,
    ).single()
    if rec is None or not hasattr(rec, "get") or not isinstance(rec.get("matches"), list):
        if allow_mock_passthrough:
            return ref
        raise LookupError(f"'{ref}'에 해당하는 노드를 찾을 수 없습니다.")

    matches = [m for m in rec.get("matches") if isinstance(m, dict) and m.get("id")]
    if not matches:
        raise LookupError(f"'{ref}'에 해당하는 노드를 찾을 수 없습니다.")

    exact_ids = [m for m in matches if m.get("exact_id")]
    if len(exact_ids) == 1:
        return str(exact_ids[0]["id"])

    exact_scoped = [m for m in matches if m.get("exact_scoped")]
    if len(exact_scoped) == 1:
        return str(exact_scoped[0]["id"])
    if len(exact_scoped) > 1:
        matches = exact_scoped

    exact_cases = [m for m in matches if m.get("exact_case")]
    if len(exact_cases) == 1:
        return str(exact_cases[0]["id"])

    if len(matches) == 1:
        return str(matches[0]["id"])

    candidates = ", ".join(_format_candidate_context(m) for m in matches[:5])
    raise ValueError(
        f"'{ref}' 이름과 일치하는 노드가 {len(matches)}개 존재하여 모호합니다. '부모명 > 자식명', '도메인:노드명', 또는 정확한 ID를 지정하세요: {candidates}"
    )


def _normalize_checklist_items(raw_checklist: List[Any]) -> List[Dict[str, Any]]:
    """문자열 또는 객체 배열 형태의 체크리스트 입력을 표준 {id, text, status} 객체 배열로 정규화합니다."""
    normalized: List[Dict[str, Any]] = []
    used_ids: Set[str] = set()

    def _unique_id(preferred: str, fallback_idx: int) -> str:
        candidate = preferred or f"chk_{fallback_idx}"
        seq = fallback_idx
        while candidate in used_ids:
            seq += 1
            candidate = f"chk_{seq}"
        used_ids.add(candidate)
        return candidate

    for idx, item in enumerate(raw_checklist, start=1):
        if isinstance(item, str):
            text_val = item.strip()
            if text_val:
                normalized.append({
                    "id": _unique_id(f"chk_{idx}", idx),
                    "text": text_val,
                    "status": "Untested",
                })
        elif isinstance(item, dict):
            text_val = str(item.get("text", "")).strip()
            if not text_val:
                continue
            raw_id = str(item.get("id") or "").strip()
            item_id = _unique_id(raw_id, idx)
            raw_status = item.get("status")
            if raw_status in ("Untested", "Passed", "Failed", "Blocked"):
                status_val = raw_status
            elif item.get("checked") is True:
                status_val = "Passed"
            else:
                status_val = "Untested"
            normalized.append({
                **item,
                "id": item_id,
                "text": text_val,
                "status": status_val,
            })
    return normalized


def batch_create_subgraph(session, req: BatchSubgraphRequest) -> Dict[str, Any]:
    """
    여러 노드와 엣지를 한 번의 요청으로 일괄 생성/연결합니다.
    - 각 노드의 ref(생략 시 name)를 로컬 키로 등록하여, 같은 배치 내의 edges에서 Neo4j elementId를 미리 몰라도
      ref 또는 노드 이름으로 즉시 연결할 수 있습니다.
    - 기존 DB에 존재하는 허브/전역 배지 노드도 이름 또는 elementId로 즉시 참조/재사용(reuse_if_exists=True)할 수 있습니다.
    - 내부적으로 create_node / create_edge를 호출하여 Single Parent, Max Depth = 1, 순환 의존 방지,
      Return 가중치 0, 체크리스트 합성 및 연쇄 상태 전파 불변식을 100% 동일하게 보장합니다.
    """
    if not req.nodes and not req.edges:
        raise ValueError("일괄 생성할 노드(nodes) 또는 엣지(edges)를 최소 1개 이상 지정해야 합니다.")

    default_domain = (req.default_domain or "").strip() or None

    # 1. 기존 노드 인덱스 1회 프리패치 (O(1) 스코프 재사용 및 경로 기반 이름 해석)
    existing_ids: Dict[str, str] = {}
    existing_by_scoped_key: Dict[tuple, str] = {}
    existing_by_name_all: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    existing_by_lower: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    existing_by_parent_child_lower: Dict[tuple, List[Dict[str, Any]]] = collections.defaultdict(list)
    existing_by_domain_name_lower: Dict[tuple, List[Dict[str, Any]]] = collections.defaultdict(list)

    existing_nodes_query = (
        "MATCH (n) "
        "OPTIONAL MATCH (p)-[pr]->(n) "
        "WHERE toUpper(type(pr)) IN ['CONTAINS', 'HAS'] "
        "AND coalesce(toLower(toString(p.is_global)), 'false') <> 'true' "
        "WITH n, head(collect(p)) AS parent "
        "RETURN elementId(n) AS id, n.id AS legacy_id, n.name AS name, labels(n)[0] AS label, "
        "n.domain AS domain, n.is_global AS is_global, "
        "CASE WHEN parent IS NOT NULL THEN elementId(parent) ELSE null END AS parent_id, "
        "CASE WHEN parent IS NOT NULL THEN parent.name ELSE null END AS parent_name"
    )

    def _index_node_meta(meta: Dict[str, Any]) -> None:
        nid = meta["id"]
        existing_ids[nid] = nid
        if meta.get("legacy_id"):
            existing_ids[str(meta["legacy_id"])] = nid
        nname = meta.get("name")
        if not isinstance(nname, str) or not nname.strip():
            return
        is_glob = bool(meta.get("is_global"))
        pid = meta.get("parent_id")
        dom_low = str(meta.get("domain") or "").strip().lower()
        scope_key = ("global", nname) if is_glob else (("child", pid, nname) if pid else ("root", dom_low, nname))
        existing_by_scoped_key[scope_key] = nid
        existing_by_name_all[nname].append(meta)
        existing_by_lower[nname.lower()].append(meta)
        pname = (meta.get("parent_name") or "").strip()
        if pname:
            existing_by_parent_child_lower[(pname.lower(), nname.lower())].append(meta)
        if dom_low:
            existing_by_domain_name_lower[(dom_low, nname.lower())].append(meta)

    for r in session.run(existing_nodes_query):
        nid = str(r["id"])
        raw_glob = r.get("is_global") if hasattr(r, "get") else None
        _index_node_meta({
            "id": nid,
            "legacy_id": r.get("legacy_id") if hasattr(r, "get") else None,
            "name": r.get("name") if hasattr(r, "get") else None,
            "label": str((r.get("label") if hasattr(r, "get") else None) or "Node"),
            "domain": r.get("domain") if hasattr(r, "get") else None,
            "is_global": str(raw_glob).lower() == "true" if raw_glob is not None else False,
            "parent_id": r.get("parent_id") if hasattr(r, "get") else None,
            "parent_name": r.get("parent_name") if hasattr(r, "get") else None,
        })

    # 2. 기존 엣지 인덱스 1회 프리패치 (skip_if_exists 중복 방지용)
    existing_edges: Dict[tuple, str] = {}
    if any(e.skip_if_exists for e in req.edges):
        existing_edges_query = (
            "MATCH (src)-[r]->(tgt) "
            "RETURN elementId(r) AS id, elementId(src) AS src_id, elementId(tgt) AS tgt_id, "
            "toUpper(type(r)) AS etype, coalesce(r.action, '') AS action"
        )
        for r in session.run(existing_edges_query):
            key = (
                str(r["src_id"]),
                str(r["tgt_id"]),
                str(r["etype"]),
                str(r["action"] or "").strip(),
            )
            existing_edges[key] = str(r["id"])

    # 같은 배치 내 Contains/Has 부모 참조 사전 파악 (부모 컨테이너가 먼저 오도록 정렬 없이도 ref 매핑 지원)
    planned_parent_ref_by_target: Dict[str, str] = {}
    for e_item in req.edges:
        if str(e_item.type or "").upper() in CONTAINS_EDGE_TYPES:
            tgt_ref = (e_item.target or "").strip()
            src_ref = (e_item.source or "").strip()
            if tgt_ref and src_ref:
                planned_parent_ref_by_target[tgt_ref] = src_ref

    batch_name_counts = collections.Counter(item.name.strip() for item in req.nodes if item.name and item.name.strip())

    # 부모 노드가 자식 노드보다 뒤에 선언된 경우에도 parent_scope_id가 해석되도록 비-자식 노드를 먼저 처리합니다.
    indexed_nodes = list(enumerate(req.nodes))
    ordered_nodes = sorted(
        indexed_nodes,
        key=lambda pair: (
            1 if (((pair[1].ref or "").strip() or pair[1].name.strip()) in planned_parent_ref_by_target) else 0,
            pair[0],
        ),
    )

    node_id_map: Dict[str, str] = {}
    batch_ref_meta: Dict[str, Dict[str, Any]] = {}
    created_node_ids: List[str] = []
    created_edge_ids: List[str] = []
    nodes_created = 0
    nodes_reused = 0
    edges_created = 0
    edges_reused = 0

    def _resolve_batch_endpoint(raw_ref: str) -> str:
        ref = (raw_ref or "").strip()
        if not ref:
            raise ValueError("엣지의 source 또는 target 참조가 비어 있습니다.")
        if ref in node_id_map:
            return node_id_map[ref]
        if ref in existing_ids:
            return existing_ids[ref]
        if ">" in ref:
            p_part, c_part = [x.strip() for x in ref.split(">", 1)]
            if p_part and c_part:
                p_matches = {m["id"]: m for m in existing_by_parent_child_lower.get((p_part.lower(), c_part.lower()), [])}
                if len(p_matches) == 1:
                    return next(iter(p_matches.keys()))
                if len(p_matches) > 1:
                    cands = ", ".join(_format_candidate_context(c) for c in list(p_matches.values())[:5])
                    raise ValueError(f"엣지 참조 '{ref}'와 일치하는 노드가 여러 개입니다: {cands}")
        if ":" in ref and not ELEMENT_ID_PATTERN.match(ref):
            d_part, n_part = [x.strip() for x in ref.split(":", 1)]
            if d_part and n_part:
                d_matches = {m["id"]: m for m in existing_by_domain_name_lower.get((d_part.lower(), n_part.lower()), [])}
                if len(d_matches) == 1:
                    return next(iter(d_matches.keys()))
                if len(d_matches) > 1:
                    cands = ", ".join(_format_candidate_context(c) for c in list(d_matches.values())[:5])
                    raise ValueError(f"엣지 참조 '{ref}'와 일치하는 노드가 여러 개입니다: {cands}")

        exact_name_cands = {m["id"]: m for m in existing_by_name_all.get(ref, [])}
        if len(exact_name_cands) == 1:
            return next(iter(exact_name_cands.keys()))
        if len(exact_name_cands) > 1:
            cands = ", ".join(_format_candidate_context(c) for c in list(exact_name_cands.values())[:5])
            raise ValueError(f"엣지 참조 '{ref}'와 일치하는 동명 노드가 여러 개입니다. ref, '부모 > 자식', '도메인:이름', 또는 ID를 지정하세요: {cands}")

        lower_candidates = existing_by_lower.get(ref.lower(), [])
        unique_lower = {c["id"]: c for c in lower_candidates}
        if len(unique_lower) == 1:
            return next(iter(unique_lower.keys()))
        if len(unique_lower) > 1:
            cands = ", ".join(_format_candidate_context(c) for c in list(unique_lower.values())[:5])
            raise ValueError(f"엣지 참조 '{ref}'와 일치하는 노드가 여러 개입니다. ID를 지정하세요: {cands}")
        raise ValueError(f"엣지 연결 대상 노드를 찾을 수 없습니다: '{ref}'")

    # 3. 노드 생성 또는 기존 스코프 노드 재사용
    for _orig_idx, item in ordered_nodes:
        clean_name = item.name.strip()
        if not clean_name:
            raise ValueError("노드 이름(name)은 비어 있을 수 없습니다.")
        ref_key = (item.ref or "").strip() or clean_name

        props = dict(item.properties or {})
        eff_is_global = (
            bool(item.is_global)
            if item.is_global is not None
            else (str(props.get("is_global", "false")).lower() == "true")
        )
        if item.is_global is not None:
            props["is_global"] = "true" if eff_is_global else "false"
        eff_domain = (item.domain if item.domain is not None else (props.get("domain") or default_domain))
        eff_domain_str = str(eff_domain).strip() if eff_domain is not None else ""
        if eff_domain_str:
            props["domain"] = eff_domain_str
        if isinstance(item.checklist, list):
            props["checklist"] = _normalize_checklist_items(item.checklist)

        planned_parent_ref = planned_parent_ref_by_target.get(ref_key)
        if not planned_parent_ref and batch_name_counts[clean_name] == 1:
            planned_parent_ref = planned_parent_ref_by_target.get(clean_name)

        resolved_parent_id: Optional[str] = None
        resolved_parent_name: Optional[str] = None
        if planned_parent_ref and not eff_is_global:
            try:
                resolved_parent_id = _resolve_batch_endpoint(planned_parent_ref)
                if planned_parent_ref in batch_ref_meta:
                    resolved_parent_name = batch_ref_meta[planned_parent_ref].get("name")
            except ValueError:
                resolved_parent_id = None

        scope_key = (
            ("global", clean_name)
            if eff_is_global
            else (("child", resolved_parent_id, clean_name) if resolved_parent_id else ("root", eff_domain_str.lower(), clean_name))
        )

        reused_id: Optional[str] = None
        if item.reuse_if_exists:
            if scope_key in existing_by_scoped_key:
                reused_id = existing_by_scoped_key[scope_key]
            elif (
                not resolved_parent_id
                and item.domain is None
                and batch_name_counts[clean_name] == 1
            ):
                root_cands = [m for m in existing_by_name_all.get(clean_name, []) if not m.get("parent_id")]
                if len(root_cands) == 1:
                    reused_id = root_cands[0]["id"]

        if reused_id is not None:
            resolved_id = reused_id
            nodes_reused += 1
        else:
            resolved_id = create_node(
                session,
                NodeCreate(
                    label=item.label,
                    name=clean_name,
                    aliases=item.aliases,
                    description=item.description,
                    properties=props,
                    test_status=item.test_status,
                    is_manual_override=item.is_manual_override,
                    override_reason=item.override_reason,
                    parent_scope_id=resolved_parent_id,
                ),
            )
            nodes_created += 1
            created_node_ids.append(resolved_id)
            new_meta = {
                "id": resolved_id,
                "legacy_id": None,
                "name": clean_name,
                "label": item.label,
                "domain": eff_domain_str or None,
                "is_global": eff_is_global,
                "parent_id": resolved_parent_id,
                "parent_name": resolved_parent_name,
            }
            _index_node_meta(new_meta)

        node_id_map[ref_key] = resolved_id
        if batch_name_counts[clean_name] == 1:
            node_id_map[clean_name] = resolved_id
        batch_ref_meta[ref_key] = {"id": resolved_id, "name": clean_name}

    # 4. 엣지 생성 또는 중복 스킵
    for e_item in req.edges:
        src_id = _resolve_batch_endpoint(e_item.source)
        tgt_id = _resolve_batch_endpoint(e_item.target)
        act_norm = (e_item.action or "").strip()
        dedup_key = (src_id, tgt_id, e_item.type.upper(), act_norm)

        if e_item.skip_if_exists and dedup_key in existing_edges:
            edges_reused += 1
            continue

        new_edge_id = create_edge(
            session,
            EdgeCreate(
                source=src_id,
                target=tgt_id,
                type=e_item.type,
                action=e_item.action,
                properties=e_item.properties,
                test_status=e_item.test_status,
            ),
        )
        edges_created += 1
        created_edge_ids.append(new_edge_id)
        existing_edges[dedup_key] = new_edge_id

    return {
        "nodes_created": nodes_created,
        "nodes_reused": nodes_reused,
        "edges_created": edges_created,
        "edges_reused": edges_reused,
        "node_id_map": node_id_map,
        "created_node_ids": created_node_ids,
        "created_edge_ids": created_edge_ids,
    }


def batch_update_statuses(session, req: BatchStatusRequest) -> Dict[str, Any]:
    """
    여러 노드 또는 엣지의 테스트 상태를 한 번의 요청으로 일괄 갱신하고 연쇄 상태 전파를 수행합니다.
    - 노드 target_id에는 Neo4j elementId뿐만 아니라 고유 노드 이름(name)도 지정할 수 있습니다.
    """
    if not req.updates:
        raise ValueError("상태를 변경할 대상(updates)을 최소 1개 이상 지정해야 합니다.")

    updated_nodes = 0
    updated_edges = 0
    results: List[Dict[str, Any]] = []

    for upd in req.updates:
        if upd.target_type == "node":
            if ELEMENT_ID_PATTERN.match(upd.target_id.strip()):
                resolved_id = upd.target_id.strip()
            else:
                resolved_id = resolve_unique_node_id(session, upd.target_id, allow_mock_passthrough=True)

            eff_override = upd.is_manual_override
            if eff_override is None and upd.status == "Blocked" and upd.override_reason:
                eff_override = True

            update_node(
                session,
                resolved_id,
                NodeUpdate(
                    test_status=upd.status,
                    is_manual_override=eff_override,
                    override_reason=upd.override_reason,
                ),
            )
            updated_nodes += 1
            results.append({
                "target_type": "node",
                "target_id": upd.target_id,
                "resolved_id": resolved_id,
                "status": upd.status,
            })
        elif upd.target_type == "edge":
            new_edge_id = update_edge(
                session,
                upd.target_id.strip(),
                EdgeUpdate(test_status=upd.status),
            )
            updated_edges += 1
            results.append({
                "target_type": "edge",
                "target_id": upd.target_id,
                "resolved_id": new_edge_id,
                "status": upd.status,
            })
        else:
            raise ValueError(f"지원되지 않는 target_type입니다: '{upd.target_type}'")

    return {
        "updated_nodes": updated_nodes,
        "updated_edges": updated_edges,
        "results": results,
    }


def migrate_legacy_graph(session, dry_run: bool = False) -> Dict[str, Any]:
    """
    기존 Neo4j에 저장되어 있던 구버전 스키마 데이터를 현행 SSOT 규격으로 안전하게 호환 변환(Migration)합니다.
    1) 구버전 노드 라벨 정규화 (Modal -> Popup, API/Category -> System, UI_Element -> Component 등)
    2) 구버전/대문자 관계 타입 정규화 (CONTAINS/HAS -> Contains, RELATED -> Transition, RETURN -> Return + weight=0 등)
    3) 체크리스트 레거시 포맷(checked: bool 등) -> {id, text, status} 정규화 및 is_global/is_manual_override 타입 정규화
    4) 동일 스코프(같은 전역 공간, 같은 부모 컨테이너, 같은 도메인 루트) 내 중복 이름에 한해 '#2', '#3' 구분 접미사 부여
       (서로 다른 부모나 다른 도메인 간의 동명 노드는 스코프 단위 유일성 정책에 따라 그대로 보존)
    """
    labels_migrated = 0
    edges_migrated = 0
    checklists_migrated = 0
    props_normalized = 0
    duplicate_names_resolved = 0
    details: List[str] = []

    # 1. 노드 스캔 (라벨, 프로퍼티, 체크리스트, 소속 부모 스코프 수집)
    node_rows = list(session.run(
        "MATCH (n) "
        "OPTIONAL MATCH (p)-[pr]->(n) "
        "WHERE toUpper(type(pr)) IN ['CONTAINS', 'HAS'] "
        "AND coalesce(toLower(toString(p.is_global)), 'false') <> 'true' "
        "WITH n, head(collect(p)) AS parent "
        "RETURN elementId(n) AS id, labels(n) AS labels, n.name AS name, properties(n) AS props, "
        "CASE WHEN parent IS NOT NULL THEN elementId(parent) ELSE null END AS parent_id "
        "ORDER BY elementId(n) ASC"
    ))

    scope_seen_names: Dict[tuple, Set[str]] = collections.defaultdict(set)

    for row in node_rows:
        nid = str(row["id"])
        raw_labels = [str(l) for l in (row.get("labels") or []) if l]
        primary_label = raw_labels[0] if raw_labels else "Node"
        target_label = normalize_legacy_node_label(primary_label)

        if target_label != primary_label and re.fullmatch(IDENTIFIER_PATTERN, target_label):
            labels_migrated += 1
            details.append(f"노드 라벨 변환: '{row.get('name') or nid}' ({primary_label} → {target_label})")
            if not dry_run:
                rm_clause = " ".join(f"REMOVE n:`{l}`" for l in raw_labels if re.fullmatch(IDENTIFIER_PATTERN, l))
                session.run(f"MATCH (n) WHERE elementId(n) = $id {rm_clause} SET n:`{target_label}`", id=nid)

        raw_props = dict(row.get("props") or {})
        prop_updates: Dict[str, Any] = {}

        # is_global boolean -> 'true' / 'false' 문자열 정규화
        if "is_global" in raw_props and isinstance(raw_props["is_global"], bool):
            prop_updates["is_global"] = "true" if raw_props["is_global"] else "false"
            props_normalized += 1

        # is_manual_override 문자열 -> boolean 정규화
        if "is_manual_override" in raw_props and isinstance(raw_props["is_manual_override"], str):
            prop_updates["is_manual_override"] = raw_props["is_manual_override"].strip().lower() == "true"
            props_normalized += 1

        # 체크리스트 레거시 포맷(checked boolean / id 누락) 정규화
        deserialized = deserialize_props_from_neo4j({"checklist": raw_props.get("checklist")})
        parsed_cl = deserialized.get("checklist")
        if isinstance(parsed_cl, list) and len(parsed_cl) > 0:
            needs_cl_migration = any(
                not isinstance(it, dict)
                or "checked" in it
                or not it.get("id")
                or it.get("status") not in ("Untested", "Passed", "Failed", "Blocked")
                for it in parsed_cl
            )
            if needs_cl_migration:
                cleaned_cl = []
                for norm_it in _normalize_checklist_items(parsed_cl):
                    item_copy = dict(norm_it)
                    item_copy.pop("checked", None)
                    cleaned_cl.append(item_copy)
                prop_updates["checklist"] = json.dumps(cleaned_cl, ensure_ascii=False)
                checklists_migrated += 1
                details.append(f"체크리스트 포맷 정규화: '{row.get('name') or nid}' ({len(cleaned_cl)}개 항목)")

        # 동일 스코프 중복 이름 자동 해소
        eff_is_global = str(prop_updates.get("is_global", raw_props.get("is_global", "false"))).lower() == "true"
        parent_id = row.get("parent_id")
        eff_domain = str(raw_props.get("domain") or "").strip().lower()
        scope_bucket_key = ("global",) if eff_is_global else (("child", parent_id) if parent_id else ("root", eff_domain))

        curr_name = str(row.get("name") or "").strip()
        if curr_name:
            used_in_scope = scope_seen_names[scope_bucket_key]
            if curr_name in used_in_scope:
                seq = 2
                candidate_name = f"{curr_name} #{seq}"
                while candidate_name in used_in_scope:
                    seq += 1
                    candidate_name = f"{curr_name} #{seq}"
                used_in_scope.add(candidate_name)
                prop_updates["name"] = candidate_name
                duplicate_names_resolved += 1
                details.append(f"동일 스코프 중복 이름 분리: '{curr_name}' → '{candidate_name}'")
            else:
                used_in_scope.add(curr_name)

        if prop_updates and not dry_run:
            session.run("MATCH (n) WHERE elementId(n) = $id SET n += $updates", id=nid, updates=prop_updates)

    # 2. 엣지 스캔 (관계 타입 정규화 및 Return weight=0 보정)
    edge_rows = list(session.run(
        "MATCH (a)-[r]->(b) "
        "RETURN elementId(r) AS id, type(r) AS rel_type, properties(r) AS props "
        "ORDER BY elementId(r) ASC"
    ))
    for erow in edge_rows:
        eid = str(erow["id"])
        orig_type = str(erow.get("rel_type") or "Transition")
        target_type = normalize_legacy_edge_type(orig_type)
        e_props = dict(erow.get("props") or {})
        needs_return_weight = (target_type == "Return" and e_props.get("weight") != 0)

        if target_type != orig_type and re.fullmatch(IDENTIFIER_PATTERN, target_type):
            edges_migrated += 1
            details.append(f"엣지 타입 변환: {eid} ({orig_type} → {target_type})")
            if not dry_run:
                if target_type == "Return":
                    e_props["weight"] = 0
                session.run(
                    f"MATCH (a)-[r]->(b) WHERE elementId(r) = $id "
                    f"CREATE (a)-[r2:`{target_type}`]->(b) "
                    f"SET r2 = $props "
                    f"DELETE r",
                    id=eid,
                    props=e_props,
                )
        elif needs_return_weight:
            props_normalized += 1
            if not dry_run:
                session.run("MATCH ()-[r]->() WHERE elementId(r) = $id SET r.weight = 0", id=eid)

    total_changes = (
        labels_migrated
        + edges_migrated
        + checklists_migrated
        + props_normalized
        + duplicate_names_resolved
    )
    return {
        "status": "success",
        "dry_run": dry_run,
        "labels_migrated": labels_migrated,
        "edges_migrated": edges_migrated,
        "checklists_migrated": checklists_migrated,
        "props_normalized": props_normalized,
        "duplicate_names_resolved": duplicate_names_resolved,
        "total_changes": total_changes,
        "details": details[:50],
    }
