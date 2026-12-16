import pytest
from fastapi.testclient import TestClient
from unittest.mock import Mock, patch, MagicMock
from main import app
from database import get_db
from conftest import make_recalc_aware_session

# Create a test client
client = TestClient(app)

def test_api_create_node():
    mock_session = Mock()
    mock_check_result = Mock()
    mock_check_result.single.return_value = None  # No duplicate
    mock_create_result = Mock()
    mock_create_result.single.return_value = {"id": "n1"}
    mock_session.run.side_effect = [mock_check_result, mock_create_result]
    
    app.dependency_overrides[get_db] = lambda: mock_session
    
    response = client.post("/api/nodes", json={
        "label": "TestNode",
        "name": "Testing",
        "aliases": ["test"],
        "properties": {"foo": "bar"}
    })
    
    assert response.status_code == 200
    assert response.json() == "n1"
    
    # Clean up override
    app.dependency_overrides.clear()

def test_api_update_node():
    # 스펙 변경(TESTCASE_MODELING 5.2-1): test_status 갱신 후 하류 전파 조회 결과를 순회하므로 iterable Mock 세션 사용
    mock_session = make_recalc_aware_session(None)
    app.dependency_overrides[get_db] = lambda: mock_session
    
    response = client.put("/api/nodes/n1", json={
        "name": "Updated Testing",
        "test_status": "Passed"
    })
    
    assert response.status_code == 200
    assert response.json() == {"status": "success"}
    
    app.dependency_overrides.clear()

def test_api_delete_node():
    mock_session = Mock()
    # Mock iteration for targets query
    mock_run_result = MagicMock()
    mock_run_result.__iter__.return_value = iter([])
    mock_session.run.return_value = mock_run_result
    
    app.dependency_overrides[get_db] = lambda: mock_session
    
    response = client.delete("/api/nodes/n1")
    
    assert response.status_code == 200
    assert response.json() == {"status": "success"}
    
    app.dependency_overrides.clear()

def test_api_create_edge():
    # 스펙 변경(d54aa5f): 엣지 CRUD 후 상태 재합성 쿼리가 실행되므로 재합성 레코드를 돌려주는 Mock 사용
    mock_session = make_recalc_aware_session({"id": "e1"})
    app.dependency_overrides[get_db] = lambda: mock_session
    
    response = client.post("/api/edges", json={
        "source": "n1",
        "target": "n2",
        "type": "TESTS",
        "properties": {"foo": "bar"}
    })
    
    assert response.status_code == 200
    assert response.json() == "e1"
    
    app.dependency_overrides.clear()

def test_api_update_edge():
    mock_session = make_recalc_aware_session({"new_id": "e1", "target_id": "n2"})
    
    app.dependency_overrides[get_db] = lambda: mock_session
    
    response = client.put("/api/edges/e1", json={
        "test_status": "Failed"
    })
    
    assert response.status_code == 200
    assert response.json() == {"status": "success", "new_id": "e1"}
    
    app.dependency_overrides.clear()

def test_api_delete_edge():
    mock_session = make_recalc_aware_session({"target_id": "n2"})
    
    app.dependency_overrides[get_db] = lambda: mock_session
    
    response = client.delete("/api/edges/e1")
    
    assert response.status_code == 200
    assert response.json() == {"status": "success"}
    
    app.dependency_overrides.clear()

def test_api_node_statuses():
    # 프론트 낙관적 상태 계산 후 서버 SSOT와 재동기화하는 경량 엔드포인트 (/api/node-statuses)
    # test_status가 없는 노드는 coalesce로 'Untested'가 반환되어야 함 (Cypher에서 처리 → 여기선 그대로 매핑만 확인)
    mock_session = Mock()
    mock_session.run.return_value = iter([
        {"id": "n1", "test_status": "Passed"},
        {"id": "n2", "test_status": "Blocked"},
        {"id": "n3", "test_status": "Untested"},
    ])
    app.dependency_overrides[get_db] = lambda: mock_session

    response = client.get("/api/node-statuses")

    assert response.status_code == 200
    assert response.json() == {"n1": "Passed", "n2": "Blocked", "n3": "Untested"}
    # 상태 조회 쿼리는 1회만 실행 (전체 그래프 조회/레이아웃 재계산 없음)
    assert mock_session.run.call_count == 1
    assert "coalesce(n.test_status, 'Untested')" in mock_session.run.call_args[0][0]

    app.dependency_overrides.clear()


def test_api_get_node_and_globals_include_label_and_test_status():
    mock_session = Mock()
    mock_node_res = Mock()
    mock_node_dict = {
        "id": "4:abc:77",
        "type": "Component",
        "label": "Component",
        "name": "Global_Lang",
        "aliases": ["i18n"],
        "test_status": "Passed",
        "properties": {"is_global": "true"},
    }
    mock_single = Mock()
    mock_single.data.return_value = dict(mock_node_dict)
    mock_node_res.single.return_value = mock_single

    mock_globals_res = Mock()
    mock_globals_res.data.return_value = [dict(mock_node_dict)]

    mock_session.run.side_effect = [mock_node_res, mock_globals_res]
    app.dependency_overrides[get_db] = lambda: mock_session

    res_node = client.get("/api/nodes/4:abc:77")
    assert res_node.status_code == 200
    body_node = res_node.json()
    assert body_node["label"] == "Component"
    assert body_node["test_status"] == "Passed"
    assert body_node["properties"]["is_global"] == "true"

    res_globals = client.get("/api/globals")
    assert res_globals.status_code == 200
    body_globals = res_globals.json()
    assert len(body_globals) == 1
    assert body_globals[0]["label"] == "Component"
    assert body_globals[0]["test_status"] == "Passed"

    app.dependency_overrides.clear()


def test_resolve_unique_node_id_disambiguation_and_errors():
    from graph_service import resolve_unique_node_id

    # 1. 유일한 대소문자 무시 이름 매칭
    s1 = Mock()
    r1 = Mock()
    r1.single.return_value = {
        "matches": [{"id": "4:abc:10", "name": "메인 로비", "label": "Screen", "exact_id": False, "exact_case": True}]
    }
    s1.run.return_value = r1
    assert resolve_unique_node_id(s1, "메인 로비") == "4:abc:10"

    # 2. 대소문자 무시 중복 매칭 시 모호성 에러(ValueError) 및 후보 안내
    s2 = Mock()
    r2 = Mock()
    r2.single.return_value = {
        "matches": [
            {"id": "4:abc:11", "name": "Stage_A", "label": "Feature", "exact_id": False, "exact_case": False},
            {"id": "4:abc:12", "name": "stage_a", "label": "Screen", "exact_id": False, "exact_case": False},
        ]
    }
    s2.run.return_value = r2
    with pytest.raises(ValueError) as exc_info:
        resolve_unique_node_id(s2, "STAGE_A")
    assert "4:abc:11" in str(exc_info.value) and "4:abc:12" in str(exc_info.value)

    # 3. 존재하지 않는 노드 조회 시 LookupError
    s3 = Mock()
    r3 = Mock()
    r3.single.return_value = {"matches": []}
    s3.run.return_value = r3
    with pytest.raises(LookupError):
        resolve_unique_node_id(s3, "없는노드")


def test_api_batch_create_subgraph_and_batch_status():
    created_nodes = {}
    created_edges = []

    def _fake_create_node(_session, node_data):
        nid = f"4:batch:{len(created_nodes) + 10}"
        created_nodes[nid] = node_data
        return nid

    def _fake_create_edge(_session, edge_data):
        eid = f"5:batch:{len(created_edges) + 20}"
        created_edges.append((eid, edge_data))
        return eid

    mock_session = Mock()

    def _fake_run(query, **_kwargs):
        res = MagicMock()
        if "RETURN elementId(n) AS id, n.id AS legacy_id" in query:
            res.__iter__.return_value = iter([
                {"id": "4:hub:1", "legacy_id": None, "name": "메인 로비", "label": "Screen"},
                {"id": "4:glob:2", "legacy_id": None, "name": "다국어 키", "label": "Component"},
            ])
        elif "RETURN elementId(r) AS id, elementId(src) AS src_id" in query:
            res.__iter__.return_value = iter([
                {"id": "5:exist:1", "src_id": "4:hub:1", "tgt_id": "4:batch:10", "etype": "TRANSITION", "action": "중복 액션"},
            ])
        elif "RETURN collect(CASE WHEN n IS NULL" in query:
            ref = _kwargs.get("ref")
            if ref == "메인 로비":
                res.single.return_value = {
                    "matches": [{"id": "4:hub:1", "name": "메인 로비", "label": "Screen", "exact_id": False, "exact_case": True}]
                }
            else:
                res.single.return_value = {"matches": []}
        else:
            res.__iter__.return_value = iter([])
            res.single.return_value = None
        return res

    mock_session.run.side_effect = _fake_run
    app.dependency_overrides[get_db] = lambda: mock_session

    try:
        with patch("graph_service.create_node", side_effect=_fake_create_node), \
             patch("graph_service.create_edge", side_effect=_fake_create_edge):
            resp = client.post("/api/batch/subgraph", json={
                "default_domain": "전투",
                "nodes": [
                    {"ref": "hub", "label": "Screen", "name": "메인 로비", "reuse_if_exists": True},
                    {"ref": "A1", "label": "Screen", "name": "A1 전투 스테이지 #01", "checklist": ["입장 연출 확인"]},
                    {"ref": "A2", "label": "Popup", "name": "A2 보상 팝업", "domain": "보상"},
                ],
                "edges": [
                    {"source": "hub", "target": "A1", "type": "Transition", "action": "스테이지 1 입장"},
                    {"source": "hub", "target": "A1", "type": "Transition", "action": "중복 액션", "skip_if_exists": True},
                    {"source": "다국어 키", "target": "A2", "type": "Tests"},
                ],
            })
            assert resp.status_code == 200
            data = resp.json()
            assert data["nodes_created"] == 2
            assert data["nodes_reused"] == 1
            assert data["edges_created"] == 2
            assert data["edges_reused"] == 1
            assert data["node_id_map"]["hub"] == "4:hub:1"
            assert created_nodes["4:batch:10"].properties["domain"] == "전투"
            assert created_nodes["4:batch:10"].properties["checklist"][0]["text"] == "입장 연출 확인"
            assert created_nodes["4:batch:11"].properties["domain"] == "보상"

        # 빈 배치 요청 시 400 반환 검증
        empty_resp = client.post("/api/batch/subgraph", json={"nodes": [], "edges": []})
        assert empty_resp.status_code == 400

        # 일괄 상태 변경 + 고유 노드명 해석 + 수동 Blocked 고정 검증
        updated_calls = []
        with patch("graph_service.update_node", side_effect=lambda _s, nid, nd: updated_calls.append((nid, nd))), \
             patch("graph_service.update_edge", return_value="5:edge:99"):
            st_resp = client.post("/api/batch/status", json={
                "updates": [
                    {"target_type": "node", "target_id": "메인 로비", "status": "Blocked", "override_reason": "서버 점검"},
                    {"target_type": "edge", "target_id": "5:edge:99", "status": "Passed"},
                ]
            })
            assert st_resp.status_code == 200
            st_body = st_resp.json()
            assert st_body["updated_nodes"] == 1
            assert st_body["updated_edges"] == 1
            assert updated_calls[0][0] == "4:hub:1"
            assert updated_calls[0][1].is_manual_override is True
            assert updated_calls[0][1].override_reason == "서버 점검"
    finally:
        app.dependency_overrides.clear()


def test_domain_filtering_in_next_targets_and_audit():
    from graph_service import get_next_test_targets, audit_cross_cutting

    mock_session = Mock()

    def _run(query, **_kw):
        if "clean_edges" in query:
            return [
                {"id": "n_b1", "label": "Screen", "name": "전투 1", "domain": "전투", "clean_edges": []},
                {"id": "n_s1", "label": "Screen", "name": "상점 1", "domain": "상점", "clean_edges": []},
            ]
        if "RETURN elementId(n) AS id, labels(n)[0] AS label" in query:
            return [
                {"id": "n_b1", "label": "Screen", "name": "전투 다국어", "aliases": ["i18n"], "checklist": None, "domain": "전투"},
                {"id": "n_s1", "label": "Screen", "name": "상점 일반", "aliases": [], "checklist": None, "domain": "상점"},
            ]
        return []

    mock_session.run.side_effect = _run

    battle_targets = get_next_test_targets(mock_session, domain="전투")
    assert len(battle_targets) == 1
    assert battle_targets[0].id == "n_b1"
    assert battle_targets[0].domain == "전투"

    shop_audit = audit_cross_cutting(mock_session, "i18n", domain="상점")
    assert shop_audit.total_screens_features == 1
    assert [m["id"] for m in shop_audit.missing_nodes] == ["n_s1"]


