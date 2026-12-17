"""
Milestone 2 Challenger Empirical Stress Test Suite for MCP Server.
Adversarially tests:
1. ConnectError resilience across all 16 MCP tools
2. TimeoutException resilience across all 16 MCP tools
3. HTTP 400 Bad Request, 404, 500 error reporting and detail extraction
4. URL encoding for #Popup and special characters (#, /, :, ?, &, +, Korean) across all query/path tools
5. Checklist normalization edge cases (empty strings, invalid status, checked mapping, id collisions)
6. Invalid inputs (create_path with <2 nodes, invalid target_type)
7. Malformed backend payload handling (non-dict/non-list)
"""

import asyncio
from unittest.mock import patch, MagicMock
import httpx
import server

ALL_TOOLS = [
    ("list_nodes", {}),
    ("create_node", {"label": "Screen", "name": "Login"}),
    ("create_edge", {"source": "n1", "target": "n2"}),
    ("create_path", {"node_ids": ["n1", "n2"]}),
    ("mark_status", {"target_type": "node", "target_id": "n1", "status": "Passed"}),
    ("ask_test_status", {"query": "Login"}),
    ("get_impact_scope", {"query": "Login"}),
    ("audit_cross_cutting", {"aspect": "i18n"}),
    ("get_next_test_targets", {}),
    ("delete_node", {"node_id": "n1"}),
    ("delete_edge", {"edge_id": "e1"}),
    ("find_node", {"name": "Login"}),
    ("get_node_details", {"query": "n1"}),
    ("get_coverage", {}),
    ("mark_node_modified", {"node_id": "n1"}),
    ("acknowledge_node", {"node_id": "n1"}),
    ("update_node", {"node_id": "n1", "name": "UpdatedLogin"}),
    ("update_edge", {"edge_id": "e1", "action": "Click"}),
    ("clone_node", {"node_id": "n1", "tag": "#Copy"}),
    ("list_presets", {}),
    ("load_preset", {"preset_id": "minimal_e2e", "clean": False}),
    ("save_preset", {"preset_id": "my_preset", "name": "My Preset"}),
    ("batch_create_subgraph", {"nodes": [{"name": "A1", "label": "Screen"}]}),
    ("batch_mark_status", {"target_ids": ["A1"], "status": "Passed"}),
    ("migrate_legacy_data", {"dry_run": True}),
]

MUTATING_TOOLS = [
    ("create_node", {"label": "Screen", "name": "Login"}),
    ("create_edge", {"source": "n1", "target": "n2"}),
    ("create_path", {"node_ids": ["n1", "n2"]}),
    ("batch_create_subgraph", {"nodes": [{"name": "A1", "label": "Screen"}]}),
    ("mark_status", {"target_type": "node", "target_id": "n1", "status": "Passed"}),
    ("batch_mark_status", {"target_ids": ["A1"], "status": "Passed"}),
    ("migrate_legacy_data", {"dry_run": False}),
    ("delete_node", {"node_id": "n1"}),
    ("delete_edge", {"edge_id": "e1"}),
    ("mark_node_modified", {"node_id": "n1"}),
    ("acknowledge_node", {"node_id": "n1"}),
    ("update_node", {"node_id": "n1", "name": "UpdatedLogin"}),
    ("update_edge", {"edge_id": "e1", "action": "Click"}),
    ("clone_node", {"node_id": "n1", "tag": "#Copy"}),
    ("load_preset", {"preset_id": "minimal_e2e", "clean": False}),
    ("save_preset", {"preset_id": "my_preset", "name": "My Preset"}),
]

SUCCESS_KEYWORDS = [
    "생성 완료",
    "삭제 완료",
    "수정 완료",
    "복제 완료",
    "로드 완료",
    "저장 완료",
    "처리 완료",
    "검증 완료",
    "스펙 변경(Modified) 마킹 완료",
    "변경 확인 완료(Acknowledged)",
]


def test_all_16_tools_connect_error():
    """All 16 MCP tools must handle httpx.ConnectError without unhandled exceptions or false success."""
    with patch("httpx.Client.get", side_effect=httpx.ConnectError("Connection refused")), \
         patch("httpx.Client.post", side_effect=httpx.ConnectError("Connection refused")), \
         patch("httpx.Client.put", side_effect=httpx.ConnectError("Connection refused")), \
         patch("httpx.Client.delete", side_effect=httpx.ConnectError("Connection refused")):
        
        for tool_name, args in ALL_TOOLS:
            res = asyncio.run(server.call_tool(tool_name, args))
            assert len(res) == 1, f"Tool {tool_name} returned invalid response length: {len(res)}"
            text = res[0].text
            assert "Error" in text, f"Tool {tool_name} failed to include 'Error' on ConnectError: {text}"
            assert "Failed to connect" in text, f"Tool {tool_name} failed to include 'Failed to connect': {text}"
            for kw in SUCCESS_KEYWORDS:
                assert kw not in text, f"Tool {tool_name} falsely reported success '{kw}' during ConnectError: {text}"


def test_all_16_tools_timeout():
    """All 16 MCP tools must handle httpx.TimeoutException without unhandled exceptions or false success."""
    with patch("httpx.Client.get", side_effect=httpx.ReadTimeout("Read timed out")), \
         patch("httpx.Client.post", side_effect=httpx.ReadTimeout("Read timed out")), \
         patch("httpx.Client.put", side_effect=httpx.ReadTimeout("Read timed out")), \
         patch("httpx.Client.delete", side_effect=httpx.ReadTimeout("Read timed out")):
        
        for tool_name, args in ALL_TOOLS:
            res = asyncio.run(server.call_tool(tool_name, args))
            assert len(res) == 1, f"Tool {tool_name} returned invalid response length: {len(res)}"
            text = res[0].text
            assert "Error" in text, f"Tool {tool_name} failed to include 'Error' on Timeout: {text}"
            assert "Request timed out" in text, f"Tool {tool_name} failed to include 'Request timed out': {text}"
            for kw in SUCCESS_KEYWORDS:
                assert kw not in text, f"Tool {tool_name} falsely reported success '{kw}' during Timeout: {text}"


def test_http_400_bad_request_formats():
    """Verify HTTP 400, 404, 500 responses with diverse error payloads."""
    # 1. Simple dict detail
    mock_400_simple = MagicMock()
    mock_400_simple.status_code = 400
    mock_400_simple.text = '{"detail": "Cycle detected: A -> B -> A"}'
    mock_400_simple.json.return_value = {"detail": "Cycle detected: A -> B -> A"}

    with patch("httpx.Client.post", return_value=mock_400_simple):
        res = server._api("POST", "/api/edges", {"source": "A", "target": "B"})
        assert server._is_error(res)
        assert "Error 400: Cycle detected: A -> B -> A" in res

    # 2. Pydantic validation error list
    pydantic_detail = [{"loc": ["body", "label"], "msg": "field required", "type": "value_error.missing"}]
    mock_422 = MagicMock()
    mock_422.status_code = 422
    mock_422.text = str(pydantic_detail)
    mock_422.json.return_value = {"detail": pydantic_detail}

    with patch("httpx.Client.post", return_value=mock_422):
        res = server._api("POST", "/api/nodes", {})
        assert server._is_error(res)
        assert "Error 422:" in res
        assert "field required" in res

    # 3. Plain text error (non-JSON)
    mock_502 = MagicMock()
    mock_502.status_code = 502
    mock_502.text = "Bad Gateway"
    mock_502.json.side_effect = ValueError("Not JSON")

    with patch("httpx.Client.get", return_value=mock_502):
        res = server._api("GET", "/api/graph")
        assert server._is_error(res)
        assert "Error 502: Bad Gateway" in res


def test_mutating_tools_http_400_rejection():
    """All mutating tools must NOT report success when backend returns HTTP 400."""
    mock_400 = MagicMock()
    mock_400.status_code = 400
    mock_400.text = '{"detail": "Adversarial rejection"}'
    mock_400.json.return_value = {"detail": "Adversarial rejection"}

    with patch("httpx.Client.post", return_value=mock_400), \
         patch("httpx.Client.put", return_value=mock_400), \
         patch("httpx.Client.delete", return_value=mock_400), \
         patch("httpx.Client.get", return_value=mock_400):
        
        for tool_name, args in MUTATING_TOOLS:
            res = asyncio.run(server.call_tool(tool_name, args))
            text = res[0].text
            assert "Error 400: Adversarial rejection" in text, f"Tool {tool_name} failed to return error detail: {text}"
            for kw in SUCCESS_KEYWORDS:
                assert kw not in text, f"Tool {tool_name} falsely reported success on 400: {text}"


def test_url_encoding_adversarial_special_chars():
    """Verify safe URL encoding for #Popup, slashes, colons, ampersands, spaces, and Korean."""
    recorded_urls = []

    def fake_get(url):
        recorded_urls.append(("GET", url))
        mock = MagicMock()
        mock.status_code = 200
        mock.json.return_value = {}
        return mock

    def fake_post(url, json=None):
        recorded_urls.append(("POST", url))
        mock = MagicMock()
        mock.status_code = 200
        mock.json.return_value = "new_id"
        return mock

    def fake_put(url, json=None):
        recorded_urls.append(("PUT", url))
        mock = MagicMock()
        mock.status_code = 200
        mock.json.return_value = "updated"
        return mock

    def fake_delete(url):
        recorded_urls.append(("DELETE", url))
        mock = MagicMock()
        mock.status_code = 200
        mock.json.return_value = "deleted"
        return mock

    with patch("httpx.Client.get", side_effect=fake_get), \
         patch("httpx.Client.post", side_effect=fake_post), \
         patch("httpx.Client.put", side_effect=fake_put), \
         patch("httpx.Client.delete", side_effect=fake_delete):

        # 1. list_nodes with #Popup & complex filter
        asyncio.run(server.call_tool("list_nodes", {"filter": "#Popup & Modal/v1"}))
        assert ("GET", f"{server.BASE_URL}/api/graph?filter=%23Popup%20%26%20Modal%2Fv1") in recorded_urls

        # 2. ask_test_status with Korean and #Popup
        asyncio.run(server.call_tool("ask_test_status", {"query": "#Popup 팝업 화면:1"}))
        assert ("GET", f"{server.BASE_URL}/api/qa/status-summary?q=%23Popup%20%ED%8C%9D%EC%97%85%20%ED%99%94%EB%A9%B4%3A1") in recorded_urls

        # 3. get_impact_scope with slashes and hashes
        asyncio.run(server.call_tool("get_impact_scope", {"query": "Feature#1/Sub:A"}))
        assert ("GET", f"{server.BASE_URL}/api/qa/impact-scope?q=Feature%231%2FSub%3AA") in recorded_urls

        # 4. audit_cross_cutting with Korean aspect and scope_root_id
        asyncio.run(server.call_tool("audit_cross_cutting", {"aspect": "#다국어/i18n", "scope_root_id": "Screen#1/A"}))
        assert ("GET", f"{server.BASE_URL}/api/qa/audit-cross-cutting?aspect=%23%EB%8B%A4%EA%B5%AD%EC%96%B4%2Fi18n&scope_root_id=Screen%231%2FA") in recorded_urls

        # 5. delete_node with special chars in ID
        asyncio.run(server.call_tool("delete_node", {"node_id": "node#1/with:slash?query=1&b=2"}))
        assert ("DELETE", f"{server.BASE_URL}/api/nodes/node%231%2Fwith%3Aslash%3Fquery%3D1%26b%3D2") in recorded_urls

        # 6. delete_edge with special chars in ID
        asyncio.run(server.call_tool("delete_edge", {"edge_id": "edge#1/with:slash?query=1&b=2"}))
        assert ("DELETE", f"{server.BASE_URL}/api/edges/edge%231%2Fwith%3Aslash%3Fquery%3D1%26b%3D2") in recorded_urls

        # 7. get_node_details with special chars in query
        asyncio.run(server.call_tool("get_node_details", {"query": "node#1/with:slash"}))
        assert ("GET", f"{server.BASE_URL}/api/nodes/node%231%2Fwith%3Aslash/details") in recorded_urls

        # 8. mark_node_modified with special chars in ID
        asyncio.run(server.call_tool("mark_node_modified", {"node_id": "node#1/with:slash"}))
        assert ("POST", f"{server.BASE_URL}/api/nodes/node%231%2Fwith%3Aslash/mark-modified") in recorded_urls

        # 9. acknowledge_node with special chars in ID
        asyncio.run(server.call_tool("acknowledge_node", {"node_id": "node#1/with:slash"}))
        assert ("POST", f"{server.BASE_URL}/api/nodes/node%231%2Fwith%3Aslash/acknowledge") in recorded_urls

        # 10. mark_status (node & edge) with special chars in ID
        asyncio.run(server.call_tool("mark_status", {"target_type": "node", "target_id": "node#1/with:slash", "status": "Passed"}))
        assert ("PUT", f"{server.BASE_URL}/api/nodes/node%231%2Fwith%3Aslash") in recorded_urls
        asyncio.run(server.call_tool("mark_status", {"target_type": "edge", "target_id": "edge#1/with:slash", "status": "Passed"}))
        assert ("PUT", f"{server.BASE_URL}/api/edges/edge%231%2Fwith%3Aslash") in recorded_urls


def test_checklist_normalization_edge_cases():
    """Verify _normalize_checklist edge cases and synthesis."""
    # 1. Blank and whitespace strings stripped
    norm = server._normalize_checklist(["", "   ", "Valid Item"])
    assert len(norm) == 1
    assert norm[0]["text"] == "Valid Item"
    assert norm[0]["status"] == "Untested"

    # 2. Dicts with empty text stripped
    norm2 = server._normalize_checklist([{"text": ""}, {"text": "   "}, {"text": "Check A", "checked": True}])
    assert len(norm2) == 1
    assert norm2[0]["text"] == "Check A"
    assert norm2[0]["status"] == "Passed"

    # 3. ID collision auto-renumbering
    norm3 = server._normalize_checklist([
        {"id": "c1", "text": "First"},
        {"id": "c1", "text": "Second"},
        {"id": "c1", "text": "Third"}
    ])
    ids = [item["id"] for item in norm3]
    assert len(ids) == len(set(ids)), f"Duplicate IDs detected: {ids}"


def test_invalid_tool_inputs():
    """Verify tool parameter guards."""
    # 1. create_path with < 2 nodes
    res = asyncio.run(server.call_tool("create_path", {"node_ids": ["single_node"]}))
    assert "Error: 최소 2개의 노드 ID가 필요합니다" in res[0].text

    # 2. mark_status with invalid target_type
    res = asyncio.run(server.call_tool("mark_status", {"target_type": "screen", "target_id": "n1", "status": "Passed"}))
    assert "Error: 지원되지 않는 target_type입니다" in res[0].text

    # 3. unknown tool
    res = asyncio.run(server.call_tool("nonexistent_tool", {}))
    assert "Unknown tool: nonexistent_tool" in res[0].text


def test_malformed_backend_responses():
    """Verify tools handle unexpected non-dict or non-list payloads gracefully."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = "unexpected string"

    with patch("httpx.Client.get", return_value=mock_resp):
        res1 = asyncio.run(server.call_tool("list_nodes", {}))
        assert "Error: 백엔드 응답 형식이 올바르지 않습니다" in res1[0].text

        res2 = asyncio.run(server.call_tool("ask_test_status", {"query": "test"}))
        assert "Error: 백엔드 응답 형식이 올바르지 않습니다" in res2[0].text

        res3 = asyncio.run(server.call_tool("get_coverage", {}))
        assert "Error: 백엔드 응답 형식이 올바르지 않습니다" in res3[0].text

        res4 = asyncio.run(server.call_tool("get_next_test_targets", {}))
        assert "Error: 백엔드 응답 형식이 올바르지 않습니다" in res4[0].text


def test_new_copilot_tools_checklist_edge_clone_and_presets():
    """Verify update_node (checklist append/update + domain), update_edge, clone_node, mark_node_modified(note), and preset tools."""
    captured_puts = []
    captured_posts = []

    def fake_get(url):
        resp = MagicMock()
        resp.status_code = 200
        if "/api/presets" in url:
            resp.json.return_value = [
                {"id": "minimal_e2e", "name": "Minimal", "node_count": 3, "edge_count": 2, "is_protected": True}
            ]
        else:
            resp.json.return_value = {
                "id": "n1",
                "name": "상점 팝업",
                "properties": {
                    "is_global": "false",
                    "checklist": [{"id": "chk_1", "text": "Dimmed 클릭 닫힘", "status": "Untested"}],
                },
            }
        return resp

    def fake_put(url, json=None):
        captured_puts.append((url, json))
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"status": "success", "new_id": "e_retyped"}
        return resp

    def fake_post(url, json=None):
        captured_posts.append((url, json))
        resp = MagicMock()
        resp.status_code = 200
        if "/clone" in url:
            resp.json.return_value = {
                "cloned_root_id": "n_clone",
                "cloned_node_ids": ["n_clone", "c_clone"],
                "cloned_edge_ids": ["e_clone"],
                "name": "상점 팝업 #이벤트",
            }
        elif "/load" in url:
            resp.json.return_value = {"nodes_created": 3, "edges_created": 2, "backup_preset_id": "_autobackup_1"}
        elif url.endswith("/api/presets"):
            resp.json.return_value = {"preset_id": "my_p", "name": "My Preset", "node_count": 3, "edge_count": 2}
        else:
            resp.json.return_value = {"status": "success"}
        return resp

    with patch("httpx.Client.get", side_effect=fake_get), \
         patch("httpx.Client.put", side_effect=fake_put), \
         patch("httpx.Client.post", side_effect=fake_post):

        # 1. update_node: append checklist + update existing item status + set domain while preserving is_global
        res_upd = asyncio.run(server.call_tool("update_node", {
            "node_id": "n1",
            "domain": "상점",
            "append_checklist": ["ESC 닫힘 확인"],
            "update_checklist_item": {"target": "chk_1", "status": "Passed"},
        }))
        assert "노드 수정 완료" in res_upd[0].text
        put_props = captured_puts[0][1]["properties"]
        assert put_props["is_global"] == "false"
        assert put_props["domain"] == "상점"
        assert len(put_props["checklist"]) == 2
        assert put_props["checklist"][0]["status"] == "Passed"
        assert put_props["checklist"][1]["text"] == "ESC 닫힘 확인"

        # 2. update_edge
        res_edge = asyncio.run(server.call_tool("update_edge", {
            "edge_id": "e1",
            "type": "Return",
            "action": "닫기 터치",
        }))
        assert "엣지 수정 완료" in res_edge[0].text
        assert "e_retyped" in res_edge[0].text

        # 3. clone_node & mark_node_modified(note)
        res_clone = asyncio.run(server.call_tool("clone_node", {"node_id": "n1", "tag": "#이벤트"}))
        assert "노드 복제 완료" in res_clone[0].text
        res_mod = asyncio.run(server.call_tool("mark_node_modified", {"node_id": "n1", "note": "가격 개편"}))
        assert "가격 개편" in res_mod[0].text
        assert captured_posts[-1][1] == {"note": "가격 개편"}

        # 4. preset tools
        res_list = asyncio.run(server.call_tool("list_presets", {}))
        assert "[기본 보호]" in res_list[0].text
        res_load = asyncio.run(server.call_tool("load_preset", {"preset_id": "minimal_e2e", "clean": True}))
        assert "프리셋 로드 완료" in res_load[0].text
        res_save = asyncio.run(server.call_tool("save_preset", {"preset_id": "my_p", "name": "My Preset"}))
        assert "프리셋 저장 완료" in res_save[0].text


def test_batch_subgraph_status_domain_filters_and_ssot_schemas():
    """Verify connection pooling, SSOT 9-label/7-edge schemas, batch tools, name-based create_path, and domain/status filters."""
    # 1. Persistent HTTP client pooling
    c1 = server._get_http_client()
    c2 = server._get_http_client()
    assert c1 is c2 and not c1.is_closed
    server._close_http_client()
    c3 = server._get_http_client()
    assert c3 is not c1 and not c3.is_closed

    # 2. Official 9 node labels & 7 edge types in tool schemas (Popup included, legacy Modal excluded)
    tools = asyncio.run(server.list_tools())
    tool_map = {t.name: t for t in tools}
    assert len(tool_map) == 25
    assert "migrate_legacy_data" in tool_map
    create_node_label_desc = tool_map["create_node"].inputSchema["properties"]["label"]["description"]
    assert "Popup" in create_node_label_desc
    assert "Modal" not in create_node_label_desc
    create_edge_type_desc = tool_map["create_edge"].inputSchema["properties"]["type"]["description"]
    for et in ("Transition", "Contains", "Displays", "Depends_On", "Triggers", "Tests", "Return"):
        assert et in create_edge_type_desc

    # 3. Validation guards for new batch tools
    err_empty_batch = asyncio.run(server.call_tool("batch_create_subgraph", {}))
    assert "Error:" in err_empty_batch[0].text
    err_empty_status = asyncio.run(server.call_tool("batch_mark_status", {}))
    assert "Error:" in err_empty_status[0].text
    err_missing_status = asyncio.run(server.call_tool("batch_mark_status", {"target_ids": ["A1"]}))
    assert "Error:" in err_missing_status[0].text

    sample_graph = {
        "nodes": [
            {"id": "n_hub", "label": "Screen", "name": "메인 로비", "aliases": ["Lobby"], "test_status": "Passed", "properties": {"domain": "시스템"}},
            {"id": "n_a1", "label": "Screen", "name": "A1 전투 스테이지", "aliases": ["Stage1"], "test_status": "Passed", "properties": {"domain": "전투"}},
            {"id": "n_a2", "label": "Popup", "name": "A2 전투 실패 팝업", "aliases": ["#Popup"], "test_status": "Failed", "properties": {"domain": "전투"}},
            {"id": "n_s1", "label": "Screen", "name": "패키지 상점", "aliases": [], "test_status": "Untested", "properties": {"domain": "상점"}},
        ],
        "edges": [
            {"id": "e_1", "source": "n_hub", "target": "n_a1", "type": "Transition", "action": "전투 입장", "test_status": "Passed", "properties": {}},
            {"id": "e_2", "source": "n_a1", "target": "n_a2", "type": "Displays", "action": "패배 시 노출", "test_status": "Failed", "properties": {}},
            {"id": "e_3", "source": "n_hub", "target": "n_s1", "type": "Transition", "action": "상점 탭", "test_status": "Untested", "properties": {}},
        ],
    }

    recorded_calls = []

    def fake_api(method, path, body=None):
        recorded_calls.append((method, path, body))
        if method == "GET" and path.startswith("/api/graph"):
            return sample_graph
        if method == "GET" and path.startswith("/api/nodes/"):
            return {
                "id": "n_a2",
                "label": "Popup",
                "name": "A2 전투 실패 팝업",
                "domain": "전투",
                "test_status": "Failed",
                "is_global": False,
                "aliases": ["#Popup"],
                "checklist": [],
                "incoming_edges": [],
                "outgoing_edges": [],
            }
        if method == "GET" and path.startswith("/api/qa/status-summary"):
            return {
                "id": "n_a2",
                "name": "A2 전투 실패 팝업",
                "label": "Popup",
                "domain": "전투",
                "test_status": "Failed",
                "incoming_statuses": {"Passed": 1},
            }
        if method == "GET" and path.startswith("/api/qa/next-targets"):
            return [
                {"id": "n_a1", "name": "A1 전투 스테이지", "label": "Screen", "domain": "전투", "incoming_requirements_met": True, "untested_reasons": ["진입 가능"]}
            ]
        if method == "GET" and path.startswith("/api/qa/audit-cross-cutting"):
            return {
                "aspect_queried": "다국어",
                "total_screens_features": 2,
                "coverage_rate": 50.0,
                "gap_summary": "2개 중 1개 누락",
                "missing_nodes": [{"id": "n_a2", "label": "Popup", "name": "A2 전투 실패 팝업", "domain": "전투"}],
            }
        if method == "POST" and path == "/api/batch/subgraph":
            return {
                "nodes_created": 2,
                "nodes_reused": 1,
                "edges_created": 2,
                "edges_reused": 0,
                "node_id_map": {"hub": "n_hub", "A1": "n_a1", "A2": "n_a2"},
            }
        if method == "POST" and path == "/api/batch/status":
            return {
                "updated_nodes": len(body.get("updates", [])),
                "updated_edges": 0,
                "results": [],
            }
        if method == "POST" and path == "/api/graph/migrate-legacy":
            return {
                "status": "success",
                "dry_run": bool(body.get("dry_run")),
                "backup_preset_id": "_autobackup_123",
                "labels_migrated": 2,
                "edges_migrated": 1,
                "checklists_migrated": 1,
                "props_normalized": 0,
                "duplicate_names_resolved": 1,
                "total_changes": 5,
                "details": ["노드 라벨 변환: '구형 팝업' (Modal → Popup)"],
            }
        if method == "POST" and path == "/api/edges":
            return "e_new"
        return {}

    with patch("server._api", side_effect=fake_api):
        # 4. batch_create_subgraph normalizes checklist & sends default_domain
        res_batch = asyncio.run(server.call_tool("batch_create_subgraph", {
            "default_domain": "전투",
            "nodes": [
                {"ref": "hub", "name": "메인 로비", "label": "Screen"},
                {"ref": "A1", "name": "A1 전투 스테이지", "checklist": ["배경 BGM 확인"]},
            ],
            "edges": [{"source": "hub", "target": "A1", "type": "Transition", "action": "전투 입장"}],
        }))
        assert "서브그래프 일괄 생성 완료" in res_batch[0].text
        sent_batch_body = recorded_calls[-1][2]
        assert sent_batch_body["default_domain"] == "전투"
        assert sent_batch_body["nodes"][1]["checklist"][0]["text"] == "배경 BGM 확인"

        # 5. batch_mark_status supports target_ids shorthand + updates list
        res_bstatus = asyncio.run(server.call_tool("batch_mark_status", {
            "target_ids": ["A1 전투 스테이지", "A2 전투 실패 팝업"],
            "status": "Passed",
            "updates": [{"target_id": "패키지 상점", "status": "Blocked", "override_reason": "점검"}],
        }))
        assert "일괄 상태 변경 처리 완료: 노드 3개" in res_bstatus[0].text

        # 6. create_path resolves unique node names & attaches per-hop actions
        res_path = asyncio.run(server.call_tool("create_path", {
            "node_ids": ["메인 로비", "A1 전투 스테이지", "A2 전투 실패 팝업"],
            "type": "Transition",
            "actions": ["전투 입장", "패배 연출"],
        }))
        assert "경로 생성 완료: 메인 로비 → A1 전투 스테이지 → A2 전투 실패 팝업" in res_path[0].text
        edge_posts = [c for c in recorded_calls if c[0] == "POST" and c[1] == "/api/edges"]
        assert edge_posts[0][2]["source"] == "n_hub" and edge_posts[0][2]["target"] == "n_a1"
        assert edge_posts[0][2]["action"] == "전투 입장"
        assert edge_posts[1][2]["action"] == "패배 연출"

        # 7. Domain & status visibility + filtering across query/analytics tools
        res_list_dom = asyncio.run(server.call_tool("list_nodes", {"domain": "전투"}))
        assert "노드 2개, 엣지 2개" in res_list_dom[0].text
        assert "[도메인: 전투]" in res_list_dom[0].text
        assert "(전투 입장)" in res_list_dom[0].text

        res_find_dom = asyncio.run(server.call_tool("find_node", {"domain": "전투", "test_status": "Failed"}))
        assert "검색 결과: 1개" in res_find_dom[0].text
        assert "A2 전투 실패 팝업 [도메인: 전투]" in res_find_dom[0].text
        assert "domain: 전투" in res_find_dom[0].text

        res_details = asyncio.run(server.call_tool("get_node_details", {"query": "A2"}))
        assert "도메인(Domain): 전투" in res_details[0].text

        res_ask = asyncio.run(server.call_tool("ask_test_status", {"query": "A2"}))
        assert "도메인: 전투" in res_ask[0].text

        res_cov_all = asyncio.run(server.call_tool("get_coverage", {}))
        assert "도메인별 노드 진행률" in res_cov_all[0].text
        assert "전투 (2개)" in res_cov_all[0].text

        res_cov_dom = asyncio.run(server.call_tool("get_coverage", {"domain": "전투"}))
        assert "[도메인: 전투]" in res_cov_dom[0].text
        assert "## 노드 (2개)" in res_cov_dom[0].text

        res_next_dom = asyncio.run(server.call_tool("get_next_test_targets", {"domain": "전투"}))
        assert "[도메인: 전투]" in res_next_dom[0].text
        assert any(c[1] == "/api/qa/next-targets?domain=%EC%A0%84%ED%88%AC" for c in recorded_calls)

        res_audit_dom = asyncio.run(server.call_tool("audit_cross_cutting", {"aspect": "다국어", "domain": "전투"}))
        assert "[도메인: 전투]" in res_audit_dom[0].text
        assert any("domain=%EC%A0%84%ED%88%AC" in c[1] for c in recorded_calls if "audit-cross-cutting" in c[1])

        # 8. migrate_legacy_data MCP tool formatting
        res_mig = asyncio.run(server.call_tool("migrate_legacy_data", {"dry_run": False}))
        assert "레거시 데이터 호환 변환 완료 (총 5건)" in res_mig[0].text
        assert "_autobackup_123" in res_mig[0].text


if __name__ == "__main__":
    test_all_16_tools_connect_error()
    test_all_16_tools_timeout()
    test_http_400_bad_request_formats()
    test_mutating_tools_http_400_rejection()
    test_url_encoding_adversarial_special_chars()
    test_checklist_normalization_edge_cases()
    test_invalid_tool_inputs()
    test_malformed_backend_responses()
    test_new_copilot_tools_checklist_edge_clone_and_presets()
    test_batch_subgraph_status_domain_filters_and_ssot_schemas()
    print("All Challenger M2 empirical stress tests passed successfully!")
