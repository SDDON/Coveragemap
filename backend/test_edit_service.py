import pytest
from unittest.mock import Mock, patch, MagicMock
from graph_service import create_node, update_node, delete_node, create_edge, update_edge, delete_edge
from models import NodeCreate, NodeUpdate, EdgeCreate, EdgeUpdate
from pydantic import ValidationError
from conftest import make_recalc_aware_session

def test_create_node():
    mock_session = Mock()
    mock_check_result = Mock()
    mock_check_result.single.return_value = None  # No duplicate
    mock_create_result = Mock()
    mock_create_result.single.return_value = {"id": "mock_node_id"}
    mock_session.run.side_effect = [mock_check_result, mock_create_result]

    node_data = NodeCreate(
        label="Component",
        name="Backend",
        aliases=["api"],
        properties={"status": "active"},
        test_status="Passed"
    )

    node_id = create_node(mock_session, node_data)
    
    assert node_id == "mock_node_id"
    assert mock_session.run.call_count == 2
    called_query = mock_session.run.call_args_list[1][0][0]
    assert "CREATE (n:`Component`)" in called_query
    
    called_kwargs = mock_session.run.call_args_list[1][1]
    assert called_kwargs["name"] == "Backend"
    assert called_kwargs["aliases"] == ["api"]
    assert called_kwargs["test_status"] == "Passed"
    assert called_kwargs["properties"] == {"status": "active"}

def test_update_node():
    # 스펙 변경(TESTCASE_MODELING 5.2-1): test_status가 바뀌면 하류 Depends_On/Tests 노드로 연쇄 전파 조회가 이어집니다.
    # (하류 조회는 빈 결과를 돌려주는 Mock 세션 사용 → 호출 수 = 중복 이름 검사 1 + SET 1 + 하류 조회 1)
    mock_session = make_recalc_aware_session(None)
    
    node_data = NodeUpdate(
        name="New Backend",
        test_status="Failed"
    )
    
    update_node(mock_session, "mock_node_id", node_data)
    
    assert mock_session.run.call_count == 3
    dup_query = mock_session.run.call_args_list[0][0][0]
    assert "AND elementId(n) <> $id RETURN elementId(n)" in dup_query

    called_query = mock_session.run.call_args_list[1][0][0]
    assert "MATCH (n) WHERE elementId(n) = $id" in called_query
    assert "SET n.name = $name, n.test_status = $test_status" in called_query
    
    called_kwargs = mock_session.run.call_args_list[1][1]
    assert called_kwargs["id"] == "mock_node_id"
    assert called_kwargs["name"] == "New Backend"
    assert called_kwargs["test_status"] == "Failed"

    # 하류 전파 조회는 상태 의존 엣지(DEPENDS_ON/TESTS)만 대상으로 합니다. (Return/흐름 엣지 제외)
    downstream_query = mock_session.run.call_args_list[2][0][0]
    assert "toUpper(type(r)) IN $dep_types" in downstream_query
    assert mock_session.run.call_args_list[2][1]["dep_types"] == ["DEPENDS_ON", "TESTS"]

def test_update_node_without_status_does_not_propagate():
    # 이름만 바꾸는 편집은 상태에 영향이 없으므로 하류 전파 조회를 하지 않습니다 (중복 이름 검사 1 + SET 1).
    mock_session = make_recalc_aware_session(None)
    update_node(mock_session, "mock_node_id", NodeUpdate(name="Only Rename"))
    assert mock_session.run.call_count == 2

def test_delete_node():
    mock_session = Mock()
    mock_check_global = Mock()
    mock_check_global.single.return_value = {"is_global": "false", "rel_count": 0}
    mock_targets_result = MagicMock()
    mock_targets_result.__iter__.return_value = iter([])
    mock_delete_result = Mock()
    mock_session.run.side_effect = [mock_check_global, mock_targets_result, mock_delete_result]
    
    delete_node(mock_session, "mock_node_id")
    
    # Called 3 times: check global, find targets, DETACH DELETE
    assert mock_session.run.call_count == 3
    called_queries = [args[0][0] for args in mock_session.run.call_args_list]
    assert any("MATCH (n)-[r]->(target)" in q for q in called_queries)
    assert any("DETACH DELETE n" in q for q in called_queries)

def test_create_edge():
    # ?ㅽ럺 蹂寃?d54aa5f): ?ｌ? ?앹꽦 ??????몃뱶 ?곹깭 ?ы빀??荑쇰━媛 ?ㅽ뻾?섎?濡? ?ы빀???덉퐫?쒕? ?뚮젮二쇰뒗 Mock ?ъ슜
    mock_session = make_recalc_aware_session({"id": "mock_edge_id"})

    edge_data = EdgeCreate(
        source="node1",
        target="node2",
        type="DEPENDS_ON",
        properties={"weight": 1},
        test_status="Untested"
    )
    
    edge_id = create_edge(mock_session, edge_data)
    
    assert edge_id == "mock_edge_id"
    # Called 3 times: once for dependency cycle check, once to create edge, once to recalc status
    assert mock_session.run.call_count == 3
    called_queries = [args[0][0] for args in mock_session.run.call_args_list]
    assert any("has_cycle" in q for q in called_queries)
    assert any("CREATE (source)-[r:`DEPENDS_ON`]->(target)" in q for q in called_queries)
    assert any("OPTIONAL MATCH (src)-[in_r]->(target)" in q for q in called_queries)

def test_update_edge():
    mock_session = make_recalc_aware_session({"new_id": "mock_edge_id", "target_id": "node2"})
    
    edge_data = EdgeUpdate(
        test_status="Passed",
        properties={"weight": 2}
    )
    
    new_id = update_edge(mock_session, "mock_edge_id", edge_data)
    assert new_id == "mock_edge_id"
    # Called twice: once to update edge, once to recalc status
    assert mock_session.run.call_count == 2
    called_queries = [args[0][0] for args in mock_session.run.call_args_list]
    assert any("MATCH ()-[r]->(target) WHERE elementId(r) = $id" in q for q in called_queries)
    assert any("OPTIONAL MATCH (src)-[in_r]->(target)" in q for q in called_queries)

def test_delete_edge():
    mock_session = make_recalc_aware_session({"target_id": "node2"})
    
    delete_edge(mock_session, "mock_edge_id")
    
    # Called twice: once to delete edge, once to recalc status
    assert mock_session.run.call_count == 2
    called_queries = [args[0][0] for args in mock_session.run.call_args_list]
    assert any("DELETE r" in q for q in called_queries)
    assert any("OPTIONAL MATCH (src)-[in_r]->(target)" in q for q in called_queries)

def test_create_edge_rejects_injection_type():
    # Cypher ?몄젥??諛⑹?: 愿怨???낆? IDENTIFIER_PATTERN(?곷Ц/?쒓?/?レ옄/諛묒쨪)留??덉슜
    with pytest.raises(ValidationError):
        EdgeCreate(source="a", target="b", type="T`]->() DETACH DELETE (x")

def test_create_node_rejects_injection_label():
    with pytest.raises(ValidationError):
        NodeCreate(label="X`) DETACH DELETE (m", name="n")

def test_get_node_full_details_parses_all_fields():
    from graph_service import get_node_full_details
    import json

    mock_session = Mock()
    mock_find_result = Mock()
    checklist_items = [
        {"id": "chk_1", "category": "Specs", "text": "Dimmed background click closes popup", "checked": True},
        {"id": "chk_2", "category": "Specs", "text": "ESC key closes popup", "checked": False},
    ]
    mock_find_result.single.return_value = {
        "id": "4:abc:101",
        "name": "RewardPopup",
        "label": "Modal",
        "aliases": ["보상 팝업", "RewardDialog"],
        "test_status": "Passed",
        "properties": {
            "name": "RewardPopup",
            "aliases": ["보상 팝업", "RewardDialog"],
            "test_status": "Passed",
            "is_global": "true",
            "is_modified": "false",
            "checklist": json.dumps(checklist_items),
            "tags": "#Popup, #Common",
        },
    }
    in_rows = [
        {
            "id": "5:abc:200",
            "type": "CONTAINS",
            "test_status": "Passed",
            "action": "Open Reward",
            "properties": {"test_status": "Passed", "action": "Open Reward"},
            "source_id": "4:abc:100",
            "source_name": "LobbyScreen",
            "source_label": "Screen",
            "source_status": "Passed",
        }
    ]
    out_rows = [
        {
            "id": "5:abc:201",
            "type": "CONTAINS",
            "test_status": "Passed",
            "action": None,
            "properties": {"test_status": "Passed"},
            "target_id": "4:abc:102",
            "target_name": "ClaimButton",
            "target_label": "UI_Element",
            "target_status": "Passed",
        },
        {
            "id": "5:abc:202",
            "type": "RETURN",
            "test_status": "Passed",
            "action": "Close Popup",
            "properties": {"test_status": "Passed", "action": "Close Popup"},
            "target_id": "4:abc:100",
            "target_name": "LobbyScreen",
            "target_label": "Screen",
            "target_status": "Passed",
        },
    ]
    mock_session.run.side_effect = [mock_find_result, in_rows, out_rows]

    details = get_node_full_details(mock_session, "보상 팝업")
    assert details is not None
    assert details["id"] == "4:abc:101"
    assert details["name"] == "RewardPopup"
    assert details["label"] == "Modal"
    assert details["aliases"] == ["보상 팝업", "RewardDialog"]
    assert details["test_status"] == "Passed"
    assert details["is_global"] is True
    assert details["is_modified"] is False
    assert details["checklist"] == checklist_items
    assert details["properties"]["tags"] == "#Popup, #Common"
    assert details["parent"] == {
        "id": "4:abc:100",
        "name": "LobbyScreen",
        "label": "Screen",
        "test_status": "Passed",
    }
    assert len(details["children"]) == 1
    assert details["children"][0]["name"] == "ClaimButton"
    assert len(details["incoming_edges"]) == 1
    assert details["incoming_edges"][0]["action"] == "Open Reward"
    assert len(details["outgoing_edges"]) == 2

def test_get_node_full_details_not_found_and_empty():
    from graph_service import get_node_full_details

    mock_session = Mock()
    assert get_node_full_details(mock_session, "   ") is None
    assert mock_session.run.call_count == 0

    mock_result = Mock()
    mock_result.single.return_value = None
    mock_session.run.return_value = mock_result
    assert get_node_full_details(mock_session, "NonExistentNode") is None
    assert mock_session.run.call_count == 1


def test_mcp_server_get_node_details_and_find_node():
    import asyncio
    import sys
    import types
    from pathlib import Path

    if "mcp" not in sys.modules:
        mcp_mod = types.ModuleType("mcp")
        mcp_server_mod = types.ModuleType("mcp.server")
        mcp_lowlevel_mod = types.ModuleType("mcp.server.lowlevel")
        mcp_stdio_mod = types.ModuleType("mcp.server.stdio")
        mcp_types_mod = types.ModuleType("mcp.types")

        class DummyServer:
            def __init__(self, name):
                self.name = name
            def list_tools(self):
                return lambda fn: fn
            def call_tool(self):
                return lambda fn: fn

        class DummyTool:
            def __init__(self, name, description, inputSchema):
                self.name = name
                self.description = description
                self.inputSchema = inputSchema

        class DummyTextContent:
            def __init__(self, type, text):
                self.type = type
                self.text = text

        mcp_lowlevel_mod.Server = DummyServer
        mcp_stdio_mod.stdio_server = None
        mcp_types_mod.Tool = DummyTool
        mcp_types_mod.TextContent = DummyTextContent
        sys.modules["mcp"] = mcp_mod
        sys.modules["mcp.server"] = mcp_server_mod
        sys.modules["mcp.server.lowlevel"] = mcp_lowlevel_mod
        sys.modules["mcp.server.stdio"] = mcp_stdio_mod
        sys.modules["mcp.types"] = mcp_types_mod

    mcp_dir = str(Path(__file__).resolve().parent.parent / "mcp_server")
    if mcp_dir not in sys.path:
        sys.path.insert(0, mcp_dir)
    import server as mcp_srv

    tools = asyncio.run(mcp_srv.list_tools())
    tool_names = [t.name for t in tools]
    assert "get_node_details" in tool_names
    assert "find_node" in tool_names

    mock_details_payload = {
        "id": "4:abc:13",
        "name": "공명",
        "label": "Screen",
        "aliases": ["공명", "#Resonance"],
        "test_status": "Untested",
        "is_global": True,
        "description": "영웅 공명 시스템 전역 제어 모듈",
        "issue_link": "https://jira.company.com/browse/QA-102",
        "is_manual_override": False,
        "override_reason": None,
        "is_modified": False,
        "modified_note": None,
        "checklist": [
            {"id": "c1", "text": "공명 버프 수치 계산식 정상 적용 확인", "status": "Passed"},
            {"id": "c2", "text": "속성별 공명 활성화 조건 확인", "status": "Passed"},
            {"id": "c3", "text": "4인 풀파티 공명 시너지 이펙트 확인", "status": "Untested"},
        ],
        "properties": {"is_global": "true"},
        "parent": None,
        "children": [],
        "incoming_edges": [
            {
                "id": "5:abc:1",
                "type": "Transition",
                "source_id": "4:abc:10",
                "source_name": "파티 편성 화면",
                "source_label": "Screen",
                "test_status": "Passed",
                "action": "공명 탭 터치",
                "properties": {"action": "공명 탭 터치"},
            }
        ],
        "outgoing_edges": [
            {
                "id": "5:abc:2",
                "type": "Return",
                "target_id": "4:abc:11",
                "target_name": "메인 게임",
                "target_label": "Screen",
                "test_status": "Untested",
                "action": "닫기",
                "properties": {"action": "닫기"},
            }
        ],
    }

    with patch.object(mcp_srv, "_api", return_value=mock_details_payload) as mock_api:
        res = asyncio.run(mcp_srv.call_tool("get_node_details", {"query": "공명"}))
        assert len(res) == 1
        text = res[0].text
        assert "🔍 노드 상세 정보: [Screen] 공명" in text
        assert "전역 여부(is_global): ✅ true" in text
        assert '["공명", "#Resonance"]' in text
        assert "📋 내부 체크리스트 (2/3 통과):" in text
        assert "[x] 공명 버프 수치 계산식 정상 적용 확인" in text
        assert "[ ] 4인 풀파티 공명 시너지 이펙트 확인 (Untested)" in text
        assert "파티 편성 화면 ──(action: 공명 탭 터치)──▶" in text
        assert "──[Return: 닫기]──▶ 메인 게임" in text
        mock_api.assert_called_once()

    mock_graph_payload = {
        "nodes": [
            {
                "id": "4:abc:13",
                "name": "공명",
                "label": "Screen",
                "aliases": ["공명", "#Resonance"],
                "test_status": "Untested",
                "properties": {
                    "is_global": "true",
                    "checklist": [
                        {"id": "c1", "text": "항목1", "status": "Passed"},
                        {"id": "c2", "text": "항목2", "status": "Untested"},
                    ],
                },
            },
            {
                "id": "4:abc:14",
                "name": "일반 전투 화면",
                "label": "Screen",
                "aliases": ["#Battle"],
                "test_status": "Passed",
                "properties": {"is_global": "false"},
            },
        ],
        "edges": [],
    }
    with patch.object(mcp_srv, "_api", return_value=mock_graph_payload):
        res_find = asyncio.run(
            mcp_srv.call_tool(
                "find_node",
                {"name": "#Resonance", "label": "Screen", "is_global": True, "include_details": True},
            )
        )
        find_text = res_find[0].text
        assert "검색 결과: 1개" in find_text
        assert "[🌐 Global]" in find_text
        assert "is_global: true" in find_text
        assert "checklist: 2개 (1/2 통과)" in find_text

        res_non_global = asyncio.run(
            mcp_srv.call_tool(
                "find_node",
                {"name": "화면", "is_global": False, "include_details": True},
            )
        )
        non_global_text = res_non_global[0].text
        assert "검색 결과: 1개" in non_global_text
        assert "일반 전투 화면" in non_global_text
        assert "is_global: false" in non_global_text
        assert "공명" not in non_global_text

        res_wildcard = asyncio.run(
            mcp_srv.call_tool(
                "find_node",
                {"name": "*", "is_global": True},
            )
        )
        assert "검색 결과: 1개" in res_wildcard[0].text
        assert "공명" in res_wildcard[0].text


def test_mcp_server_create_node_and_create_edge_extended():
    import asyncio
    import json
    import sys
    from pathlib import Path

    mcp_dir = str(Path(__file__).resolve().parent.parent / "mcp_server")
    if mcp_dir not in sys.path:
        sys.path.insert(0, mcp_dir)
    import server as mcp_srv

    tools = {t.name: t for t in asyncio.run(mcp_srv.list_tools())}
    node_schema_props = tools["create_node"].inputSchema["properties"]
    for key in ("label", "name", "aliases", "test_status", "is_global", "description", "checklist"):
        assert key in node_schema_props

    edge_schema_props = tools["create_edge"].inputSchema["properties"]
    for key in ("source", "target", "type", "action", "test_status"):
        assert key in edge_schema_props

    # 1) create_node: 문자열/객체 혼합 체크리스트 정규화 + is_global + description + issue_link + test_status 전달 검증
    with patch.object(mcp_srv, "_api", return_value="4:abc:999") as mock_api:
        res_node = asyncio.run(
            mcp_srv.call_tool(
                "create_node",
                {
                    "label": "Modal",
                    "name": "결제 확인 팝업 #Popup",
                    "aliases": ["#Popup", "PaymentConfirm"],
                    "test_status": "Passed",
                    "is_global": False,
                    "description": "인앱 결제 최종 확인 모달",

                    "checklist": [
                        "  상품명 및 결제 금액 텍스트 정상 노출  ",
                        "",
                        {"id": "chk_custom_2", "text": "취소 버튼 터치 시 팝업 닫힘", "status": "Passed"},
                        {"text": "배경 Dimmed 영역 터치 차단 확인", "checked": True},
                    ],
                },
            )
        )
        assert "노드 생성 완료. ID: 4:abc:999" in res_node[0].text
        mock_api.assert_called_once_with(
            "POST",
            "/api/nodes",
            {
                "label": "Modal",
                "name": "결제 확인 팝업 #Popup",
                "aliases": ["#Popup", "PaymentConfirm"],
                "test_status": "Passed",
                "description": "인앱 결제 최종 확인 모달",

                "properties": {
                    "is_global": "false",
                    "checklist": [
                        {"id": "chk_1", "text": "상품명 및 결제 금액 텍스트 정상 노출", "status": "Untested"},
                        {"id": "chk_custom_2", "text": "취소 버튼 터치 시 팝업 닫힘", "status": "Passed"},
                        {"id": "chk_4", "text": "배경 Dimmed 영역 터치 차단 확인", "checked": True, "status": "Passed"},
                    ],
                },
            },
        )

    # 2) create_node: 최소 인자 호출 시 기존 기본값 호환성 검증
    with patch.object(mcp_srv, "_api", return_value="4:abc:1000") as mock_api_min:
        asyncio.run(mcp_srv.call_tool("create_node", {"label": "Screen", "name": "타이틀 화면"}))
        mock_api_min.assert_called_once_with(
            "POST",
            "/api/nodes",
            {
                "label": "Screen",
                "name": "타이틀 화면",
                "aliases": [],
                "test_status": "Untested",
                "properties": {},
            },
        )

    # 3) create_edge: action 및 test_status 전달 검증
    with patch.object(mcp_srv, "_api", return_value="5:abc:555") as mock_edge_api:
        res_edge = asyncio.run(
            mcp_srv.call_tool(
                "create_edge",
                {
                    "source": "4:abc:10",
                    "target": "4:abc:999",
                    "type": "Transition",
                    "action": "결제하기 버튼 터치",
                    "test_status": "Passed",
                },
            )
        )
        assert "엣지 생성 완료. ID: 5:abc:555" in res_edge[0].text
        mock_edge_api.assert_called_once_with(
            "POST",
            "/api/edges",
            {
                "source": "4:abc:10",
                "target": "4:abc:999",
                "type": "Transition",
                "action": "결제하기 버튼 터치",
                "test_status": "Passed",
                "properties": {},
            },
        )

    # 4) graph_service.create_node / create_edge 레벨에서 체크리스트 직렬화 및 action 저장 검증
    mock_session = Mock()
    mock_check = Mock()
    mock_check.single.return_value = None
    mock_created = Mock()
    mock_created.single.return_value = {"id": "4:abc:999"}
    mock_session.run.side_effect = [mock_check, mock_created]

    checklist_payload = [{"id": "chk_1", "text": "항목 1", "status": "Untested"}]
    created_id = create_node(
        mock_session,
        NodeCreate(
            label="Modal",
            name="결제 확인 팝업",
            description="설명",

            test_status="Passed",
            properties={"is_global": "true", "checklist": checklist_payload},
        ),
    )
    assert created_id == "4:abc:999"
    create_kwargs = mock_session.run.call_args_list[1][1]
    assert create_kwargs["description"] == "설명"

    assert create_kwargs["test_status"] == "Passed"
    assert create_kwargs["properties"]["is_global"] == "true"
    assert json.loads(create_kwargs["properties"]["checklist"]) == checklist_payload

    edge_session = make_recalc_aware_session({"id": "5:abc:555"})
    edge_id = create_edge(
        edge_session,
        EdgeCreate(
            source="4:abc:10",
            target="4:abc:999",
            type="Transition",
            action="결제하기 버튼 터치",
            test_status="Passed",
        ),
    )
    assert edge_id == "5:abc:555"
    edge_kwargs = edge_session.run.call_args_list[0][1]
    assert edge_kwargs["action"] == "결제하기 버튼 터치"
    assert edge_kwargs["test_status"] == "Passed"

    # 5) 체크리스트 ID 충돌 방지 및 test_status 미지정 시 체크리스트 상태 기반 자동 판정 검증
    with patch.object(mcp_srv, "_api", return_value="4:abc:2000") as mock_api_auto:
        asyncio.run(
            mcp_srv.call_tool(
                "create_node",
                {
                    "label": "Modal",
                    "name": "오류 안내 팝업",
                    "checklist": [
                        {"id": "chk_2", "text": "첫 번째 항목", "status": "Passed"},
                        "두 번째 항목 (chk_2와 ID 충돌 없이 chk_3 부여)",
                        {"text": "세 번째 결함 항목", "status": "Failed"},
                    ],
                },
            )
        )
        posted_body = mock_api_auto.call_args[0][2]
        assert posted_body["test_status"] == "Failed"
        ids_assigned = [c["id"] for c in posted_body["properties"]["checklist"]]
        assert len(ids_assigned) == len(set(ids_assigned))
        assert ids_assigned == ["chk_2", "chk_3", "chk_4"]

    mock_session_auto = Mock()
    mock_check_auto = Mock()
    mock_check_auto.single.return_value = None
    mock_created_auto = Mock()
    mock_created_auto.single.return_value = {"id": "4:abc:2001"}
    mock_session_auto.run.side_effect = [mock_check_auto, mock_created_auto]
    create_node(
        mock_session_auto,
        NodeCreate(
            label="Modal",
            name="오류 안내 팝업 DB",
            properties={"checklist": [{"id": "chk_1", "text": "결함", "status": "Failed"}]},
        ),
    )
    auto_kwargs = mock_session_auto.run.call_args_list[1][1]
    assert auto_kwargs["test_status"] == "Failed"


def test_apply_clone_tag_rules():
    from graph_service import _apply_clone_tag

    existing = {"파티 편성 #일반던전", "영웅 슬롯 #일반던전", "단독 팝업", "로그인 팝업 #모바일 #게스트"}

    # 1) 기존 해시태그(#일반던전)를 새 해시태그(#아레나)로 치환
    assert _apply_clone_tag("파티 편성 #일반던전", "#아레나", existing) == "파티 편성 #아레나"
    # 2) '#' 기호 없이 태그 입력 시 자동으로 '#' 정규화 + 이미 '파티 편성 #아레나'가 존재하므로 2 부여
    assert _apply_clone_tag("파티 편성 #일반던전", "아레나", existing) == "파티 편성 #아레나2"
    assert _apply_clone_tag("파티 편성 #일반던전", "#아레나", existing) == "파티 편성 #아레나3"
    # 3) 태그 미입력(빈 문자열, None, 공백, 또는 '#' 기호만 입력) 시 기본값 '#복사본' 부착
    assert _apply_clone_tag("단독 팝업", "", existing) == "단독 팝업 #복사본"
    assert _apply_clone_tag("단독 팝업", None, existing) == "단독 팝업 #복사본2"
    assert _apply_clone_tag("단독 팝업", "#", existing) == "단독 팝업 #복사본3"
    assert _apply_clone_tag("단독 팝업", "###   ", existing) == "단독 팝업 #복사본4"
    # 4) '#' 뒤 공백이나 중복 '#' 입력 시 단일 '#태그' 토큰으로 정규화
    assert _apply_clone_tag("영웅 슬롯 #일반던전", "# 아레나", existing) == "영웅 슬롯 #아레나"
    assert _apply_clone_tag("영웅 슬롯 #일반던전", "##아레나", existing) == "영웅 슬롯 #아레나2"
    # 5) 다중 해시태그('로그인 팝업 #모바일 #게스트') 복제 시 앞선 '#모바일'은 보존하고 마지막 '#게스트'만 치환
    assert _apply_clone_tag("로그인 팝업 #모바일 #게스트", "#구글", existing) == "로그인 팝업 #모바일 #구글"
    # 6) 공백 없이 붙어있는 해시태그('보상화면#일반던전') 및 공백 포함 해시태그('파티 편성 #일반 던전') 복제 시에도 마지막 해시태그를 치환
    assert _apply_clone_tag("보상화면#일반던전", "#골드던전", existing) == "보상화면 #골드던전"
    assert _apply_clone_tag("파티 편성 #일반 던전", "#골드던전", existing) == "파티 편성 #골드던전"
    assert _apply_clone_tag("파티 편성 #일반던전", "#골드 던전", existing) == "파티 편성 #골드 던전"
    assert _apply_clone_tag("#일반던전", "#골드던전", existing) == "#골드던전"



def test_clone_node_with_children_replaces_tags_resets_statuses_and_excludes_external_edges():
    import json
    from graph_service import clone_node_with_children

    mock_session = Mock()

    # 1) Root node query result
    mock_root_res = Mock()
    mock_root_res.single.return_value = {
        "id": "4:abc:10",
        "label": "Screen",
        "name": "파티 편성 #일반던전",
        "aliases": ["PartySetup", "일반던전"],
        "description": "파티 편성 메인 컨테이너",
        "issue_link": "https://jira.example.com/browse/QA-77",
        "properties": {
            "name": "파티 편성 #일반던전",
            "test_status": "Passed",
            "is_manual_override": True,
            "override_reason": "기존 수동 고정 사유",
            "is_modified": True,
            "modified_note": "기존 스펙 변경 메모",
            "x": 120,
            "y": 340,
        },
    }

    # 2) Direct Contains children query result
    children_rows = [
        {
            "id": "4:abc:11",
            "label": "Component",
            "name": "영웅 슬롯 #일반던전",
            "aliases": ["HeroSlot"],
            "description": "영웅 배치 슬롯",
            "issue_link": None,
            "properties": {
                "name": "영웅 슬롯 #일반던전",
                "test_status": "Failed",
                "checklist": json.dumps([
                    {"id": "chk_1", "text": "영웅 드래그 배치 정상 동작", "status": "Passed"},
                    {"id": "chk_2", "text": "중복 영웅 편성 차단 확인", "status": "Failed"},
                ], ensure_ascii=False),
            },
        }
    ]

    # 3) Existing names in DB
    existing_name_rows = [
        {"name": "로비"},
        {"name": "파티 편성 #일반던전"},
        {"name": "영웅 슬롯 #일반던전"},
        {"name": "Global_I18N"},
    ]

    # 4) Incident edges (Contains + Global badge edge + External Transition edges)
    edge_rows = [
        {
            "id": "5:abc:100",
            "source_id": "4:abc:10",
            "target_id": "4:abc:11",
            "type": "Contains",
            "action": None,
            "properties": {"test_status": "Passed"},
            "source_is_global": False,
            "target_is_global": False,
        },
        {
            "id": "5:abc:101",
            "source_id": "4:abc:11",
            "target_id": "4:abc:99",
            "type": "Depends_On",
            "action": None,
            "properties": {"test_status": "Failed"},
            "source_is_global": False,
            "target_is_global": True,  # Global_I18N
        },
        {
            "id": "5:abc:102",
            "source_id": "4:abc:1",  # 외부 화면: 로비
            "target_id": "4:abc:10",
            "type": "Transition",
            "action": "파티 편성 버튼 터치",
            "properties": {"test_status": "Passed", "action": "파티 편성 버튼 터치"},
            "source_is_global": False,
            "target_is_global": False,
        },
        {
            "id": "5:abc:103",
            "source_id": "4:abc:10",
            "target_id": "4:abc:2",  # 외부 화면: 전투 시작
            "type": "Transition",
            "action": "출전 버튼 터치",
            "properties": {"test_status": "Passed", "action": "출전 버튼 터치"},
            "source_is_global": False,
            "target_is_global": False,
        },
    ]

    mock_new_root = Mock()
    mock_new_root.single.return_value = {"id": "4:abc:20"}
    mock_new_child = Mock()
    mock_new_child.single.return_value = {"id": "4:abc:21"}
    mock_new_contains_edge = Mock()
    mock_new_contains_edge.single.return_value = {"id": "5:abc:200"}
    mock_new_global_edge = Mock()
    mock_new_global_edge.single.return_value = {"id": "5:abc:201"}

    mock_session.run.side_effect = [
        mock_root_res,
        children_rows,
        existing_name_rows,
        edge_rows,
        mock_new_root,
        mock_new_child,
        mock_new_contains_edge,
        mock_new_global_edge,
    ]

    result = clone_node_with_children(mock_session, "4:abc:10", tag="#아레나")
    assert result is not None
    assert result["cloned_root_id"] == "4:abc:20"
    assert result["name"] == "파티 편성 #아레나"
    assert result["cloned_node_ids"] == ["4:abc:20", "4:abc:21"]
    # 외부 로비/전투 화면과의 Transition 엣지 2개는 제외되고 Contains 1개 + Global_I18N 1개만 복제됨
    assert result["cloned_edge_ids"] == ["5:abc:200", "5:abc:201"]
    assert mock_session.run.call_count == 8

    # 복제된 부모 노드 검증
    root_create_query, root_create_kwargs = mock_session.run.call_args_list[4][0][0], mock_session.run.call_args_list[4][1]
    assert "CREATE (n:`Screen`)" in root_create_query
    assert "n.test_status = 'Untested'" in root_create_query
    assert "n.is_manual_override = false" in root_create_query
    assert root_create_kwargs["name"] == "파티 편성 #아레나"
    assert "아레나" in root_create_kwargs["aliases"]
    assert root_create_kwargs["description"] == "파티 편성 메인 컨테이너"

    assert "is_modified" not in root_create_kwargs["properties"]
    assert "is_manual_override" not in root_create_kwargs["properties"]
    assert "x" not in root_create_kwargs["properties"]

    # 복제된 자식 노드 및 체크리스트 Untested 초기화 검증
    child_create_kwargs = mock_session.run.call_args_list[5][1]
    assert child_create_kwargs["name"] == "영웅 슬롯 #아레나"
    assert "아레나" in child_create_kwargs["aliases"]
    cloned_checklist = json.loads(child_create_kwargs["properties"]["checklist"])
    assert cloned_checklist == [
        {"id": "chk_1", "text": "영웅 드래그 배치 정상 동작", "status": "Untested"},
        {"id": "chk_2", "text": "중복 영웅 편성 차단 확인", "status": "Untested"},
    ]

    # 복제된 Contains 엣지 및 글로벌 배지 엣지 검증
    contains_edge_query, contains_edge_kwargs = mock_session.run.call_args_list[6][0][0], mock_session.run.call_args_list[6][1]
    assert "CREATE (source)-[r:`Contains`]->(target)" in contains_edge_query
    assert "r.test_status = 'Untested'" in contains_edge_query
    assert contains_edge_kwargs["source_id"] == "4:abc:20"
    assert contains_edge_kwargs["target_id"] == "4:abc:21"
    assert "test_status" not in contains_edge_kwargs["properties"]

    global_edge_query, global_edge_kwargs = mock_session.run.call_args_list[7][0][0], mock_session.run.call_args_list[7][1]
    assert "CREATE (source)-[r:`Depends_On`]->(target)" in global_edge_query
    assert "r.test_status = 'Untested'" in global_edge_query
    assert global_edge_kwargs["source_id"] == "4:abc:21"
    assert global_edge_kwargs["target_id"] == "4:abc:99"

    # 존재하지 않는 노드 복제 요청 시 None 반환
    mock_empty_session = Mock()
    mock_not_found = Mock()
    mock_not_found.single.return_value = None
    mock_empty_session.run.return_value = mock_not_found
    assert clone_node_with_children(mock_empty_session, "non-existent") is None


def test_clone_child_node_directly_and_child_to_child_internal_edges():
    from graph_service import clone_node_with_children

    # A) 자식 노드를 직접 단독 복제할 때: 원본 부모로부터 들어오는 Contains 엣지는 외부 노드로 간주되어 복제되지 않아야 함
    mock_child_session = Mock()
    mock_child_root = Mock()
    mock_child_root.single.return_value = {
        "id": "4:abc:11",
        "label": "Component",
        "name": "영웅 슬롯 #일반던전",
        "aliases": ["HeroSlot"],
        "description": "단독 복제 대상 자식",
        "issue_link": None,
        "properties": {"name": "영웅 슬롯 #일반던전", "test_status": "Passed"},
    }
    child_edges = [
        {
            "id": "5:abc:100",
            "source_id": "4:abc:10",  # 원본 부모 (그룹 외부)
            "target_id": "4:abc:11",
            "type": "Contains",
            "action": None,
            "properties": {"test_status": "Passed"},
            "source_is_global": False,
            "target_is_global": False,
        },
        {
            "id": "5:abc:105",
            "source_id": "4:abc:88",  # 역방향 글로벌 배지 (Global -> Child)
            "target_id": "4:abc:11",
            "type": "Displays",
            "action": None,
            "properties": {"test_status": "Passed"},
            "source_is_global": True,
            "target_is_global": False,
        },
    ]
    mock_created_standalone = Mock()
    mock_created_standalone.single.return_value = {"id": "4:abc:31"}
    mock_created_in_global_edge = Mock()
    mock_created_in_global_edge.single.return_value = {"id": "5:abc:301"}

    mock_child_session.run.side_effect = [
        mock_child_root,
        [],  # 직속 자식 없음
        [{"name": "영웅 슬롯 #일반던전"}],
        child_edges,
        mock_created_standalone,
        mock_created_in_global_edge,
    ]

    res_child = clone_node_with_children(mock_child_session, "4:abc:11", tag="#길드전")
    assert res_child is not None
    assert res_child["cloned_root_id"] == "4:abc:31"
    assert res_child["name"] == "영웅 슬롯 #길드전"
    assert res_child["cloned_node_ids"] == ["4:abc:31"]
    # 원본 부모로부터의 Contains 엣지(5:abc:100)는 제외되고 역방향 글로벌 배지 엣지(5:abc:301)만 복제됨
    assert res_child["cloned_edge_ids"] == ["5:abc:301"]
    in_global_kwargs = mock_child_session.run.call_args_list[5][1]
    assert in_global_kwargs["source_id"] == "4:abc:88"
    assert in_global_kwargs["target_id"] == "4:abc:31"


def test_update_edge_same_type_skips_recreate_and_diff_type_recreates():
    # 1) 요청된 type이 기존 관계의 type(r)과 동일(대소문자 무관)하면 DELETE/CREATE 없이 SET만 수행해 ID 보존
    mock_session_same = Mock()
    mock_type_check = Mock()
    mock_type_check.single.return_value = {"rel_type": "Contains"}
    mock_set_res = Mock()
    mock_set_res.single.return_value = {"new_id": "5:abc:10", "target_id": "4:abc:2"}
    mock_recalc = Mock()
    mock_recalc.single.return_value = {
        "current_status": "Untested",
        "is_override": None,
        "is_global": None,
        "checklist": None,
        "inputs": [],
    }
    mock_session_same.run.side_effect = [mock_type_check, mock_set_res, mock_recalc]

    same_id = update_edge(
        mock_session_same,
        "5:abc:10",
        EdgeUpdate(type="Contains", test_status="Passed", action="Open Sub"),
    )
    assert same_id == "5:abc:10"
    executed_queries = [c[0][0] for c in mock_session_same.run.call_args_list]
    assert not any("DELETE r" in q for q in executed_queries)
    assert any("SET r.test_status = $test_status, r.action = $action" in q for q in executed_queries)

    # 2) 요청된 type이 기존 관계의 type(r)과 다르면 새 관계 생성 후 기존 관계 삭제
    mock_session_diff = Mock()
    mock_type_check_diff = Mock()
    mock_type_check_diff.single.return_value = {"rel_type": "Contains"}
    mock_recreate_res = Mock()
    mock_recreate_res.single.return_value = {"new_id": "5:abc:99", "target_id": "4:abc:2"}
    mock_session_diff.run.side_effect = [mock_type_check_diff, mock_recreate_res, mock_recalc]

    diff_id = update_edge(
        mock_session_diff,
        "5:abc:10",
        EdgeUpdate(type="Transition", test_status="Passed"),
    )
    assert diff_id == "5:abc:99"
    diff_queries = [c[0][0] for c in mock_session_diff.run.call_args_list]
    assert any("CREATE (a)-[r2:`Transition`]->(b)" in q and "DELETE r" in q for q in diff_queries)


def test_update_edge_properties_cannot_overwrite_status_or_action():
    """
    EdgeUpdate(test_status="Passed", properties={"test_status": "Blocked", "action": "stale"}) 호출 시
    Cypher 매개변수에 전달되는 test_status는 'Passed'여야 하며, properties 딕셔너리에서 test_status, action,
    id, source, target, type 등 예약어가 제거되어 명시적 필드를 덮어쓰지 않아야 합니다.
    """
    mock_session = make_recalc_aware_session({"new_id": "e1", "target_id": "n2"})
    
    edge_data = EdgeUpdate(
        test_status="Passed",
        action="새 액션",
        properties={
            "test_status": "Blocked",   # 오래된 캐시값
            "action": "옛 액션",        # 오래된 캐시값
            "source": "n1",             # 예약어
            "target": "n2",             # 예약어
            "custom_note": "정상 사용자 속성"
        }
    )

    update_edge(mock_session, "e1", edge_data)

    query = mock_session.run.call_args_list[0][0][0]
    kwargs = mock_session.run.call_args_list[0][1]

    # Cypher에서 += $properties가 명시적 SET 앞에 오는지 검증
    prop_idx = query.find("r += $properties")
    status_idx = query.find("r.test_status = $test_status")
    action_idx = query.find("r.action = $action")
    assert prop_idx != -1 and status_idx != -1 and action_idx != -1
    assert prop_idx < status_idx, "r += $properties must precede r.test_status in Cypher query"
    assert prop_idx < action_idx, "r += $properties must precede r.action in Cypher query"

    # kwargs에 전달된 값 검증
    assert kwargs["test_status"] == "Passed"
    assert kwargs["action"] == "새 액션"
    assert "test_status" not in kwargs["properties"]
    assert "action" not in kwargs["properties"]
    assert kwargs["properties"].get("custom_note") == "정상 사용자 속성"


def test_update_node_properties_cannot_overwrite_reserved_fields():
    """
    NodeUpdate(name="NewName", test_status="Passed", properties={"name": "StaleName", "test_status": "Failed"})
    호출 시 name과 test_status는 명시적 값으로 유지되어야 하며, properties 내부에서 예약어가 제거되어야 합니다.
    """
    mock_session = make_recalc_aware_session(None)

    node_data = NodeUpdate(
        name="NewName",
        test_status="Passed",
        properties={
            "name": "StaleName",
            "test_status": "Failed",
            "label": "StaleLabel",
            "id": "stale_id",
            "is_manual_override": True,
            "custom_tag": "v1.2"
        }
    )

    update_node(mock_session, "mock_node_id", node_data)

    query = mock_session.run.call_args_list[1][0][0]
    kwargs = mock_session.run.call_args_list[1][1]

    prop_idx = query.find("n += $properties")
    name_idx = query.find("n.name = $name")
    status_idx = query.find("n.test_status = $test_status")

    assert prop_idx != -1 and name_idx != -1 and status_idx != -1
    assert prop_idx < name_idx, "n += $properties must precede n.name"
    assert prop_idx < status_idx, "n += $properties must precede n.test_status"

    assert kwargs["name"] == "NewName"
    assert kwargs["test_status"] == "Passed"
    assert "name" not in kwargs["properties"]
    assert "test_status" not in kwargs["properties"]
    assert kwargs["properties"].get("custom_tag") == "v1.2"


def test_create_edge_dependency_cycle_and_self_loop_rejected():
    """
    Depends_On 또는 Tests 엣지 생성 시:
    1) source == target 셀프루프는 ValueError("Self-loop dependency is not allowed.") 발생
    2) target -> source 경로가 이미 존재하는 순환의 경우 ValueError("Dependency cycle detected.") 발생
    """
    mock_session = Mock()

    # 1. 셀프 루프
    self_loop = EdgeCreate(source="node_a", target="node_a", type="Depends_On")
    with pytest.raises(ValueError) as exc:
        create_edge(mock_session, self_loop)
    assert "Self-loop" in str(exc.value)

    # 2. 순환 감지 (target -> source 경로 존재)
    cycle_edge = EdgeCreate(source="node_a", target="node_b", type="Depends_On")
    mock_cycle_res = Mock()
    mock_cycle_res.single.return_value = {"has_cycle": True}
    mock_session.run.return_value = mock_cycle_res

    with pytest.raises(ValueError) as exc:
        create_edge(mock_session, cycle_edge)
    assert "Dependency cycle detected" in str(exc.value)


def test_return_edge_weight_zero():
    """Return 엣지 생성 시 weight 속성이 자동으로 0으로 설정되는지 검증합니다."""
    mock_session = make_recalc_aware_session({"id": "mock_return_edge"})

    edge_data = EdgeCreate(
        source="node1",
        target="node2",
        type="Return",
        properties={"custom_prop": "val"},
        test_status="Untested"
    )

    edge_id = create_edge(mock_session, edge_data)
    assert edge_id == "mock_return_edge"
    # CREATE 쿼리의 properties 파라미터에 weight: 0이 포함되어 있는지 확인
    create_call = [c for c in mock_session.run.call_args_list if "CREATE (source)-[r:`Return`]" in c[0][0]][0]
    kwargs = create_call[1]
    assert kwargs["properties"].get("weight") == 0


def test_runtime_security_headers_and_guards():
    """
    런타임 보안 하드닝 검증:
    1) 모든 API 응답에 X-Content-Type-Options, X-Frame-Options, Referrer-Policy, Permissions-Policy 헤더가 포함되는지 확인
    2) /api/dev/reset-seed가 비-루프백(외부 IP) 클라이언트 요청을 403으로 차단하는지 확인
    3) sanitize_node_properties / sanitize_edge_properties가 제어문자(\x00 등) 및 128자 초과 키를 제거하는지 확인
    4) load_preset_to_neo4j가 MAX_PRESET_NODES 한도 초과 프리셋을 400으로 차단하는지 확인
    """
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    import main as main_mod
    import preset_service as ps
    from graph_service import sanitize_node_properties, sanitize_edge_properties

    client = TestClient(main_mod.app)
    resp = client.get("/api/presets")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "no-referrer"
    assert "geolocation=()" in resp.headers.get("Permissions-Policy", "")

    # 비-루프백 호스트 차단 확인
    fake_req = Mock()
    fake_req.client = Mock()
    fake_req.client.host = "203.0.113.55"
    with pytest.raises(HTTPException) as exc_info:
        main_mod.api_reset_seed(request=fake_req, session=Mock())
    assert exc_info.value.status_code == 403

    # 속성 키 제어문자 및 길이 한도 검증
    cleaned_node = sanitize_node_properties({
        "valid_key": "ok",
        "bad\x00key": "drop",
        "bad\nkey": "drop",
        "x" * 129: "drop",
        "id": "reserved_drop",
    })
    assert cleaned_node == {"valid_key": "ok"}

    cleaned_edge = sanitize_edge_properties({
        "edge_meta": 123,
        "ctrl\x1fkey": "drop",
        "source": "reserved_drop",
    })
    assert cleaned_edge == {"edge_meta": 123}

    # 프리셋 노드 수 상한 검증
    oversized_preset = {
        "nodes": [{"id": f"n_{i}", "label": "Screen"} for i in range(ps.MAX_PRESET_NODES + 1)],
        "edges": [],
    }
    with patch.object(ps, "get_preset", return_value=oversized_preset):
        with pytest.raises(HTTPException) as preset_exc:
            ps.load_preset_to_neo4j(Mock(), "dummy_id", clean=False)
        assert preset_exc.value.status_code == 400


def test_update_node_rejects_duplicate_name():
    """update_node에서 다른 노드가 이미 사용 중인 이름으로 변경하려 하면 ValueError를 발생시켜야 합니다."""
    mock_session = Mock()
    mock_dup = Mock()
    mock_dup.single.return_value = {"id": "other_node_id"}
    mock_session.run.return_value = mock_dup

    with pytest.raises(ValueError, match="중복된 이름입니다"):
        update_node(mock_session, "my_node_id", NodeUpdate(name="타이틀 화면"))


def test_contains_hierarchy_invariants_reject_multi_parent_depth_and_global():
    """Contains/Has 엣지 생성·변경 시 다중 부모(Single Parent), 2단 중첩(Max Depth=1), 글로벌 포함을 차단해야 합니다."""
    # 1) 다중 부모 거부
    mock_mp = Mock()
    res_mp = Mock()
    res_mp.single.return_value = {
        "contains_global_violation": False,
        "multi_parent_violation": True,
        "max_depth_violation": False,
    }
    mock_mp.run.return_value = res_mp
    with pytest.raises(ValueError, match="Single Parent"):
        create_edge(mock_mp, EdgeCreate(source="parent2", target="child1", type="Contains"))

    # 2) 최대 깊이(Max Depth = 1) 거부
    mock_depth = Mock()
    res_depth = Mock()
    res_depth.single.return_value = {
        "contains_global_violation": False,
        "multi_parent_violation": False,
        "max_depth_violation": True,
    }
    mock_depth.run.return_value = res_depth
    with pytest.raises(ValueError, match="Max Depth = 1"):
        create_edge(mock_depth, EdgeCreate(source="child1", target="grandchild1", type="Has"))

    # 3) 전역(Global) 노드 포함 거부 (update_edge로 타입을 Contains로 바꿀 때도 동일 검증)
    mock_upd = Mock()
    res_type = Mock()
    res_type.single.return_value = {"source_id": "screen1", "target_id": "global1", "rel_type": "Transition"}
    res_glob = Mock()
    res_glob.single.return_value = {
        "contains_global_violation": True,
        "multi_parent_violation": False,
        "max_depth_violation": False,
    }
    mock_upd.run.side_effect = [res_type, res_glob]
    with pytest.raises(ValueError, match="전역\\(Global\\)"):
        update_edge(mock_upd, "edge_1", EdgeUpdate(type="Contains"))


def test_get_next_test_targets_excludes_global_badge_sources():
    """get_next_test_targets 쿼리가 글로벌 배지 노드 및 배지 부착 엣지를 선행 조건에서 제외하는지 검증합니다."""
    from graph_service import get_next_test_targets

    mock_session = Mock()
    mock_session.run.return_value = [
        {
            "id": "screen_1",
            "label": "Screen",
            "name": "로비 화면",
            "clean_edges": [],
        }
    ]
    targets = get_next_test_targets(mock_session)
    executed_cypher = mock_session.run.call_args[0][0]
    assert "src.is_global" in executed_cypher
    assert "r.is_badge_attachment" in executed_cypher
    assert len(targets) == 1
    assert targets[0].incoming_requirements_met is True


def test_save_node_positions_batch_and_reset():
    """save_node_positions가 루트 좌표/접힘 상태 일괄 저장 및 reset 초기화를 수행하는지 검증합니다."""
    from graph_service import save_node_positions

    mock_session = Mock()
    res_reset = Mock()
    res_reset.single.return_value = {"cnt": 3}
    res_save = Mock()
    res_save.single.return_value = {"updated_count": 2}
    mock_session.run.side_effect = [res_reset, res_save]

    out = save_node_positions(
        mock_session,
        positions=[
            {"id": "n1", "x": 120.5, "y": 340.0, "is_collapsed": True},
            {"id": "n2", "is_collapsed": False},
        ],
        reset=True,
    )
    assert out == {"status": "success", "updated_count": 2, "reset_count": 3}
    reset_cypher = mock_session.run.call_args_list[0][0][0]
    save_cypher = mock_session.run.call_args_list[1][0][0]
    save_items = mock_session.run.call_args_list[1][1]["items"]
    assert "REMOVE n.layout_x, n.layout_y" in reset_cypher
    assert "SET n.layout_x" in save_cypher
    assert save_items[0]["has_x"] is True and save_items[0]["is_collapsed"] is True
    assert save_items[1]["has_x"] is False and save_items[1]["has_collapsed"] is True


def test_run_propagation_memoizes_dependent_targets_no_n_plus_one():
    """큐에 여러 노드가 있을 때 _run_propagation이 동일 노드의 _dependent_targets를 중복 조회하지 않는지 검증합니다."""
    from graph_service import _run_propagation

    dep_query_counts = {}

    def side_effect(query, **kwargs):
        res = MagicMock()
        if "IN $dep_types" in query:
            nid = kwargs["id"]
            dep_query_counts[nid] = dep_query_counts.get(nid, 0) + 1
            adj = {
                "n1": ["n2", "n3", "n4"],
                "n2": ["n4"],
                "n3": ["n4"],
                "n4": [],
            }
            res.__iter__.return_value = iter([{"next_id": x} for x in adj.get(nid, [])])
            return res
        if "OPTIONAL MATCH (src)-[in_r]->(target)" in query:
            res.single.return_value = {
                "current_status": "Untested",
                "is_override": False,
                "is_global": False,
                "checklist": None,
                "inputs": [{"edge_type": "DEPENDS_ON", "edge_status": "Untested", "src_status": "Failed"}],
            }
            return res
        res.single.return_value = None
        return res

    mock_session = Mock()
    mock_session.run.side_effect = side_effect

    _run_propagation(mock_session, ["n1", "n2", "n3", "n4"])
    # 각 노드당 _dependent_targets DB 쿼리가 최대 1회만 호출되어야 함
    assert all(cnt == 1 for cnt in dep_query_counts.values())





