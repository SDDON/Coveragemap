import os
import threading
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Query, HTTPException, Response, Request
from fastapi.middleware.cors import CORSMiddleware
from typing import Optional, List
from database import get_db, close_driver
from models import (
    GraphResponse, NodeCreate, NodeUpdate, EdgeCreate, EdgeUpdate,
    PresetCreate, PresetImportRequest, ModifiedMark, NodeCloneRequest, NodeCloneResponse,
    NodePositionsBatchRequest,
    BatchSubgraphRequest, BatchSubgraphResponse, BatchStatusRequest, BatchStatusResponse,
    LegacyMigrationRequest, LegacyMigrationResponse
)
from graph_service import (
    fetch_graph_from_neo4j, process_graph, convert_to_response,
    create_node, update_node, delete_node,
    create_edge, update_edge, delete_edge,
    get_impact_nodes, deserialize_props_from_neo4j,
    mark_node_modified, acknowledge_node_modification, get_node_statuses,
    clone_node_with_children, sanitize_node_properties, save_node_positions,
    ELEMENT_ID_PATTERN, resolve_unique_node_id, batch_create_subgraph, batch_update_statuses,
    migrate_legacy_graph
)
from preset_service import (
    list_presets, get_preset, load_preset_to_neo4j, save_current_graph_as_preset,
    create_auto_backup, delete_preset, import_preset_json
)
import uvicorn

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    close_driver()

app = FastAPI(title="CoverageMap API", lifespan=lifespan)

# 동시 reset-seed 요청 경합 방지를 위한 스레드 락
_reset_seed_lock = threading.Lock()
_revision_lock = threading.Lock()
_graph_revision = 0


def bump_graph_revision() -> int:
    """그래프 상태가 변경될 때마다 단조 증가 리비전을 갱신합니다 (MCP 외부 변경 시 브라우저 경량 동기화용)."""
    global _graph_revision
    with _revision_lock:
        _graph_revision += 1
        return _graph_revision

# CORS 설정: 와일드카드(*) + credentials=True 취약점을 제거하고 로컬 출처 및 환경 변수 우선 적용
port_str = os.getenv("PORT", os.getenv("BACKEND_PORT", "8190"))
try:
    server_port = int(port_str)
except ValueError:
    server_port = 8190

default_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    f"http://localhost:{server_port}",
    f"http://127.0.0.1:{server_port}",
]
cors_env = os.getenv("CORS_ORIGINS", "").strip()
allowed_origins = [o.strip() for o in cors_env.split(",") if o.strip()] if cors_env else default_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    return response

@app.get("/api/health")
def api_health(session = Depends(get_db)):
    try:
        session.run("RETURN 1")
        return {"status": "ok", "db": "ok", "graph_revision": _graph_revision}
    except Exception as e:
        return {"status": "error", "db": "error", "message": str(e), "graph_revision": _graph_revision}

@app.get("/api/graph", response_model=GraphResponse)
def get_graph(
    response: Response,
    max_depth: Optional[int] = Query(None, ge=0, description="Maximum depth for graph traversal"),
    filter: Optional[str] = Query(None, description="Filter string to search nodes"),
    debounce_id: Optional[str] = Query(None, description="Debounce ID for frontend syncing"),
    session = Depends(get_db)
):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    # Fetch from Neo4j
    full_graph = fetch_graph_from_neo4j(session)
    
    # Process using NetworkX
    processed_graph = process_graph(full_graph, filter_str=filter, max_depth=max_depth)
    
    # Convert to response
    return convert_to_response(processed_graph, debounce_id=debounce_id)

@app.get("/api/aliases", response_model=List[str])
def get_aliases(response: Response, session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    """Return all unique normalized aliases present in the current graph."""
    result = session.run("MATCH (n) WHERE n.aliases IS NOT NULL UNWIND n.aliases AS alias RETURN DISTINCT alias")
    from graph_service import _normalize_aliases
    aliases = set()
    for record in result:
        alias = record["alias"]
        if alias:
            for n_alias in _normalize_aliases(alias):
                aliases.add(n_alias)
    return sorted(list(aliases))

@app.put("/api/aliases/{old_alias}")
def api_rename_alias(old_alias: str, new_alias: str = Query(...), session = Depends(get_db)):
    try:
        from graph_service import rename_alias
        rename_alias(session, old_alias, new_alias)
        bump_graph_revision()
        return {"status": "success"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/api/aliases/{alias_name}")
def api_delete_alias(alias_name: str, session = Depends(get_db)):
    try:
        from graph_service import delete_alias
        delete_alias(session, alias_name)
        bump_graph_revision()
        return {"status": "success"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/nodes", response_model=str)
def api_create_node(node: NodeCreate, session = Depends(get_db)):
    try:
        node_id = create_node(session, node)
        bump_graph_revision()
        return node_id
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/nodes/positions")
def api_save_node_positions(body: NodePositionsBatchRequest, session = Depends(get_db)):
    """루트 노드의 수동 드래그 배치 좌표(layout_x, layout_y) 및 컨테이너 접힘 상태(is_collapsed)를 일괄 저장/초기화합니다."""
    try:
        res = save_node_positions(
            session,
            positions=body.positions,
            reset=body.reset,
            node_ids=body.node_ids,
        )
        bump_graph_revision()
        return res
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/globals")
def api_get_globals(session = Depends(get_db)):
    try:
        query = (
            "MATCH (n) WHERE n.is_global = 'true' "
            "RETURN elementId(n) AS id, labels(n)[0] AS type, labels(n)[0] AS label, "
            "n.name AS name, coalesce(n.aliases, []) AS aliases, "
            "n.description AS description, "
            "coalesce(n.test_status, 'Untested') AS test_status, "
            "coalesce(n.is_manual_override, false) AS is_manual_override, "
            "n.override_reason AS override_reason, "
            "properties(n) AS properties"
        )
        res = session.run(query).data()
        for item in res:
            raw_props = deserialize_props_from_neo4j(item.get("properties") or {})
            item["properties"] = sanitize_node_properties(raw_props)
        return res
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/nodes/{node_id}/details")
def api_get_node_details(node_id: str, session = Depends(get_db)):
    """특정 노드의 전체 프로퍼티, 전역 여부, 체크리스트, 부모/자식 및 진입/진출 엣지를 상세 조회합니다."""
    from graph_service import get_node_full_details
    res = get_node_full_details(session, node_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"'{node_id}'에 해당하는 노드를 찾을 수 없습니다.")
    return res

@app.get("/api/nodes/{node_id}")
def api_get_node(node_id: str, session = Depends(get_db)):
    try:
        query = (
            "MATCH (n) WHERE elementId(n) = $id "
            "RETURN elementId(n) AS id, labels(n)[0] AS type, labels(n)[0] AS label, "
            "n.name AS name, coalesce(n.aliases, []) AS aliases, "
            "coalesce(n.test_status, 'Untested') AS test_status, "
            "coalesce(n.is_manual_override, false) AS is_manual_override, "
            "n.override_reason AS override_reason, "
            "properties(n) AS properties"
        )
        res = session.run(query, id=node_id).single()
        if not res:
            try:
                resolved_id = resolve_unique_node_id(session, node_id)
            except LookupError:
                raise HTTPException(status_code=404, detail="Node not found")
            if resolved_id != node_id:
                res = session.run(query, id=resolved_id).single()
        if not res:
            raise HTTPException(status_code=404, detail="Node not found")
        data = res.data()
        raw_props = deserialize_props_from_neo4j(data.get("properties") or {})
        data["properties"] = sanitize_node_properties(raw_props)
        return data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.put("/api/nodes/{node_id}")
def api_update_node(node_id: str, node: NodeUpdate, session = Depends(get_db)):
    try:
        target_id = node_id.strip()
        if not ELEMENT_ID_PATTERN.match(target_id):
            target_id = resolve_unique_node_id(session, target_id, allow_mock_passthrough=True)
        update_node(session, target_id, node)
        bump_graph_revision()
        return {"status": "success"}
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/api/nodes/{node_id}")
def api_delete_node(node_id: str, session = Depends(get_db)):
    try:
        target_id = node_id.strip()
        if not ELEMENT_ID_PATTERN.match(target_id):
            target_id = resolve_unique_node_id(session, target_id, allow_mock_passthrough=True)
        delete_node(session, target_id)
        bump_graph_revision()
        return {"status": "success"}
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

# ─── Change Impact Ripple Highlight (TESTCASE 스펙 7.4) ─────────────
@app.post("/api/nodes/{node_id}/mark-modified")
def api_mark_node_modified(node_id: str, body: Optional[ModifiedMark] = None, session = Depends(get_db)):
    """기획/UI 변경이 발생한 노드를 수정 상태로 표시합니다 (is_modified=true, modified_note 기록)."""
    note_val = (body.note if body else "") or ""
    res = mark_node_modified(session, node_id, note_val)
    if not res:
        try:
            resolved_id = resolve_unique_node_id(session, node_id)
            if resolved_id != node_id:
                res = mark_node_modified(session, resolved_id, note_val)
        except LookupError:
            raise HTTPException(status_code=404, detail="Node not found")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if not res:
        raise HTTPException(status_code=404, detail="Node not found")
    bump_graph_revision()
    return res

@app.post("/api/nodes/{node_id}/acknowledge")
def api_acknowledge_node(node_id: str, session = Depends(get_db)):
    """테스터가 변경 내역 확인/재검증을 마쳤음을 기록합니다 (is_modified=false)."""
    res = acknowledge_node_modification(session, node_id)
    if not res:
        try:
            resolved_id = resolve_unique_node_id(session, node_id)
            if resolved_id != node_id:
                res = acknowledge_node_modification(session, resolved_id)
        except LookupError:
            raise HTTPException(status_code=404, detail="Node not found")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if not res:
        raise HTTPException(status_code=404, detail="Node not found")
    bump_graph_revision()
    return res

@app.post("/api/nodes/{node_id}/clone", response_model=NodeCloneResponse)
def api_clone_node(node_id: str, body: Optional[NodeCloneRequest] = None, session = Depends(get_db)):
    """노드(및 직속 Contains/Has 자식 노드, 내부 엣지, 글로벌 배지 엣지)를 새 태그로 복제하고 상태를 Untested로 초기화합니다."""
    try:
        res = clone_node_with_children(session, node_id, tag=(body.tag if body else None))
        if not res:
            raise HTTPException(status_code=404, detail="Node not found")
        bump_graph_revision()
        return res
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/node-statuses")
def api_node_statuses(session = Depends(get_db)):
    """연쇄 전파 이후 프론트엔드 낙관적 상태를 서버 기준으로 재동기화하기 위한 {node_id: test_status} 스냅샷."""
    return get_node_statuses(session)

@app.post("/api/edges", response_model=str)
def api_create_edge(edge: EdgeCreate, session = Depends(get_db)):
    try:
        try:
            edge_id = create_edge(session, edge)
        except ValueError as first_err:
            if "Source or target node not found" not in str(first_err):
                raise
            resolved_src = (
                edge.source.strip()
                if ELEMENT_ID_PATTERN.match(edge.source.strip())
                else resolve_unique_node_id(session, edge.source)
            )
            resolved_tgt = (
                edge.target.strip()
                if ELEMENT_ID_PATTERN.match(edge.target.strip())
                else resolve_unique_node_id(session, edge.target)
            )
            if resolved_src == edge.source and resolved_tgt == edge.target:
                raise
            resolved_edge = edge.model_copy(update={"source": resolved_src, "target": resolved_tgt})
            edge_id = create_edge(session, resolved_edge)
        bump_graph_revision()
        return edge_id
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/batch/subgraph", response_model=BatchSubgraphResponse)
def api_batch_create_subgraph(req: BatchSubgraphRequest, session = Depends(get_db)):
    """여러 노드와 엣지를 단일 요청으로 일괄 생성/연결하고 리비전을 1회 갱신합니다."""
    try:
        res = batch_create_subgraph(session, req)
        bump_graph_revision()
        return res
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/batch/status", response_model=BatchStatusResponse)
def api_batch_update_status(req: BatchStatusRequest, session = Depends(get_db)):
    """여러 노드/엣지의 테스트 상태를 단일 요청으로 일괄 갱신하고 연쇄 전파 및 리비전 갱신을 수행합니다."""
    try:
        res = batch_update_statuses(session, req)
        bump_graph_revision()
        return res
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/graph/migrate-legacy", response_model=LegacyMigrationResponse)
def api_migrate_legacy_graph(body: Optional[LegacyMigrationRequest] = None, session = Depends(get_db)):
    """
    기존 저장된 Neo4j 그래프의 구버전 라벨(Modal/API/UI_Element), 대문자/레거시 관계 타입(CONTAINS/HAS/RELATED),
    레거시 체크리스트 포맷(checked 불리언), 동일 스코프 중복 이름을 현행 규격으로 호환 변환합니다.
    실제 변환이 발생할 때만 사전 자동 백업(_autobackup_)을 생성하여 데이터 유실을 방지합니다.
    """
    try:
        dry_run = bool(body.dry_run) if body is not None else False
        preview = migrate_legacy_graph(session, dry_run=True)
        if dry_run or preview.get("total_changes", 0) == 0:
            return preview

        backup = create_auto_backup(session, "레거시 데이터 호환 변환 직전 자동 백업")
        applied = migrate_legacy_graph(session, dry_run=False)
        applied["backup_preset_id"] = backup.get("preset_id") if isinstance(backup, dict) else None
        bump_graph_revision()
        return applied
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.put("/api/edges/{edge_id}")
def api_update_edge(edge_id: str, edge: EdgeUpdate, session = Depends(get_db)):
    try:
        new_id = update_edge(session, edge_id, edge)
        bump_graph_revision()
        return {"status": "success", "new_id": new_id}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/api/edges/{edge_id}")
def api_delete_edge(edge_id: str, session = Depends(get_db)):
    try:
        delete_edge(session, edge_id)
        bump_graph_revision()
        return {"status": "success"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/impact/{node_id}")
def api_get_impact(node_id: str, session = Depends(get_db)):
    """Return all nodes connected to a global node for Impact Overlay."""
    try:
        return get_impact_nodes(session, node_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/presets")
def api_list_presets():
    """List all available presets (sample datasets)."""
    try:
        return list_presets()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/presets/import")
def api_import_preset(preset: PresetImportRequest):
    """외부 .json 프리셋 데이터를 검증 후 프리셋 목록에 등록합니다."""
    return import_preset_json(preset.model_dump())

@app.get("/api/presets/{preset_id}")
def api_get_preset(preset_id: str):
    """Get full details of a specific preset."""
    return get_preset(preset_id)

@app.delete("/api/presets/{preset_id}")
def api_delete_preset(preset_id: str):
    """사용자 생성 프리셋 또는 자동 백업을 삭제합니다 (기본 제공 샘플 프리셋은 보호)."""
    return delete_preset(preset_id)

@app.post("/api/presets/{preset_id}/load")
def api_load_preset(preset_id: str, clean: bool = Query(False, description="Clear existing database before loading (auto-backup is created first)"), session = Depends(get_db)):
    """Load a preset into Neo4j."""
    try:
        backup = None
        if clean:
            # DB 전체 교체 전 자동 백업 (복원: 프리셋 목록의 '_autobackup_' 항목)
            backup = create_auto_backup(session, f"프리셋 '{preset_id}' Clean Load")
        result = load_preset_to_neo4j(session, preset_id, clean=clean)
        bump_graph_revision()
        if backup:
            result["backup_preset_id"] = backup["preset_id"]
        return result
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/presets")
def api_save_preset(preset: PresetCreate, session = Depends(get_db)):
    """Export current Neo4j graph into a new preset JSON file."""
    try:
        return save_current_graph_as_preset(session, preset.id, preset.name, preset.description or "")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# ─── QA Copilot Endpoints (Phase 1) ─────────────────────────────────

@app.get("/api/qa/status-summary")
def api_qa_status_summary(q: str = Query(..., description="Node name or element ID"), session = Depends(get_db)):
    """특정 노드의 테스트 상태, 오버라이드 사유, 들어오는 엣지 분포 및 블로커 원인을 요약 조회합니다."""
    from graph_service import get_node_status_summary
    res = get_node_status_summary(session, q)
    if not res:
        raise HTTPException(status_code=404, detail=f"'{q}'에 해당하는 노드를 찾을 수 없습니다.")
    return res

@app.get("/api/qa/impact-scope")
def api_qa_impact_scope(q: str = Query(..., description="Changed node name or element ID"), session = Depends(get_db)):
    """특정 노드/기능 변경 시 하류 방향으로 영향을 받는 모든 노드/엣지 및 추천 회귀 테스트 범위를 산출합니다."""
    from graph_service import get_impact_scope
    res = get_impact_scope(session, q)
    if not res:
        raise HTTPException(status_code=404, detail=f"'{q}'에 해당하는 노드를 찾을 수 없습니다.")
    return res

@app.get("/api/qa/audit-cross-cutting")
def api_qa_audit_cross_cutting(
    aspect: str = Query(..., description="Cross-cutting aspect (e.g. 다국어, 화면비, 사운드, i18n)"),
    scope_root_id: Optional[str] = Query(None, description="Optional root Screen/Container node ID or name for scoped audit"),
    domain: Optional[str] = Query(None, description="Optional domain name filter (e.g. 전투, 상점)"),
    session = Depends(get_db)
):
    """화면비, 다국어, 사운드 등 필수 횡단 관심사가 전체 UI(또는 scope_root_id / domain 하위 범위)에 누락 없이 매핑되어 있는지 감사(Audit)합니다."""
    from graph_service import audit_cross_cutting
    return audit_cross_cutting(session, aspect, scope_root_id=scope_root_id, domain=domain)

@app.get("/api/qa/next-targets")
def api_qa_next_targets(
    domain: Optional[str] = Query(None, description="Optional domain name filter (e.g. 전투, 상점)"),
    session = Depends(get_db)
):
    """선행 조건이 모두 Passed되어 지금 즉시 검증을 시작할 수 있는 Untested 노드들을 추천합니다."""
    from graph_service import get_next_test_targets
    return get_next_test_targets(session, domain=domain)


# ─── Dev / Testing Endpoints ────────────────────────────────────────

@app.post("/api/dev/reset-seed")
def api_reset_seed(request: Request = None, session = Depends(get_db)):
    client_host = (request.client.host if request and getattr(request, "client", None) else "").strip().lower()
    if client_host and client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail="Development endpoints are restricted to local loopback requests only."
        )
    """개발/테스트 전용 시드 리셋 엔드포인트. ENABLE_DEV_ENDPOINTS=1 설정 시에만 허용됩니다."""
    if os.getenv("ENABLE_DEV_ENDPOINTS", "").strip().lower() not in ("true", "1", "yes"):
        raise HTTPException(
            status_code=403,
            detail="Development endpoints are disabled. Set ENABLE_DEV_ENDPOINTS=1 to enable."
        )

    with _reset_seed_lock:
        import subprocess, sys
        # E2E 테스트용 시드 리셋은 DB 전체를 지웁니다(MATCH (n) DETACH DELETE n).
        # 사용자 실데이터 유실을 막기 위해, 현재 DB가 '시드 그래프'가 아닐 때만 자동 백업을 남깁니다.
        # - 시드 마커(Game_Root)가 이미 있으면: 이전 E2E 리셋 결과이므로 백업 생략 (E2E 반복 호출 시 백업 10개 로테이션 소진 방지)
        # - 빈 DB면: 백업할 내용이 없으므로 생략
        backup = None
        record = session.run(
            "MATCH (n) RETURN count(n) AS total, "
            "count(CASE WHEN n.id = 'Game_Root' THEN 1 END) AS seed_marker"
        ).single()
        if record and record["total"] > 0 and record["seed_marker"] == 0:
            backup = create_auto_backup(session, "E2E reset-seed 직전 자동 백업")
        subprocess.run([sys.executable, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'scripts', 'seed.py'))], check=True)
        bump_graph_revision()
        return {"status": "success", "backup": backup}


if __name__ == "__main__":
    host = os.getenv("BACKEND_HOST", os.getenv("HOST", "127.0.0.1"))
    port_str = os.getenv("PORT", os.getenv("BACKEND_PORT", "8190"))
    try:
        port = int(port_str)
    except ValueError:
        port = 8190
    uvicorn.run("main:app", host=host, port=port, reload=True)

