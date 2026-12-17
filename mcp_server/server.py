# CoverageMap MCP Server
# FastAPI 백엔드(localhost:8190)를 래핑하여 AI 에이전트가 그래프를 조작할 수 있게 합니다.
# 실행: uv run python server.py

import atexit
import os
import json
import sys
import urllib.parse
import httpx
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

BACKEND_PORT = os.getenv("BACKEND_PORT") or os.getenv("PORT") or "8190"
BASE_URL = os.getenv("BACKEND_URL", f"http://localhost:{BACKEND_PORT}")

# AI_IMPLEMENTATION_SPEC.md §3.5 단일 표준 (9종 노드 라벨 / 7종 엣지 타입)
OFFICIAL_NODE_LABELS_DESC = (
    "공식 9종 노드 유형 권장: Feature, Screen, Popup, Component, Content, System, Data, TestCase, Node"
)
OFFICIAL_EDGE_TYPES_DESC = (
    "공식 7종 엣지 유형 권장: Transition, Contains, Displays, Depends_On, Triggers, Tests, Return"
)

server = Server("coveragemap")

# 백엔드 호출 간 TCP Keep-Alive 커넥션 재사용을 위한 영속 HTTP 클라이언트
_http_client: httpx.Client | None = None


def _get_http_client() -> httpx.Client:
    """재사용 가능한 httpx.Client 인스턴스를 반환합니다 (닫혔으면 재생성)."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.Client(timeout=30.0)
    return _http_client


def _close_http_client() -> None:
    """프로세스 종료 시 열려 있는 HTTP 커넥션 풀을 안전하게 정리합니다."""
    global _http_client
    if _http_client is not None and not _http_client.is_closed:
        _http_client.close()
    _http_client = None


atexit.register(_close_http_client)


def _is_error(res) -> bool:
    """_api 응답이 에러 문자열인지 여부를 판별합니다."""
    return isinstance(res, str) and res.startswith("Error")


def _api(method: str, path: str, body: dict | None = None) -> dict | list | str:
    """Helper to call the CoverageMap REST API with resilient error handling and connection pooling."""
    url = f"{BASE_URL}{path}"
    try:
        client = _get_http_client()
        if method == "GET":
            r = client.get(url)
        elif method == "POST":
            r = client.post(url, json=body)
        elif method == "PUT":
            r = client.put(url, json=body)
        elif method == "DELETE":
            r = client.delete(url)
        else:
            return f"Error: Unknown HTTP method: {method}"
        
        if r.status_code >= 400:
            error_detail = r.text
            try:
                err_json = r.json()
                if isinstance(err_json, dict) and "detail" in err_json:
                    error_detail = err_json["detail"]
                    if isinstance(error_detail, (dict, list)):
                        error_detail = json.dumps(error_detail, ensure_ascii=False)
            except Exception:
                pass
            return f"Error {r.status_code}: {error_detail}"
        
        try:
            return r.json()
        except Exception:
            return r.text
    except httpx.ConnectError as e:
        return f"Error: Failed to connect to backend server at {BASE_URL}: {e}"
    except httpx.TimeoutException as e:
        return f"Error: Request timed out contacting backend server at {BASE_URL}{path}: {e}"
    except httpx.RequestError as e:
        return f"Error: Network error contacting backend server at {BASE_URL}{path}: {e}"
    except Exception as e:
        return f"Error: Unexpected error calling {BASE_URL}{path}: {e}"



def _normalize_checklist(raw_checklist: list) -> list[dict]:
    """문자열 또는 객체 배열 형태의 체크리스트 입력을 표준 {id, text, status} 객체 배열로 정규화합니다."""
    normalized: list[dict] = []
    used_ids: set[str] = set()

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


# ─── Tool Definitions ──────────────────────────────────────────────

@server.list_tools()
async def list_tools():
    return [
        Tool(
            name="list_nodes",
            description="그래프의 노드 및 엣지 목록을 조회합니다. 각 노드의 id, label, name, domain, aliases, test_status를 반환하며, 선택적으로 alias(filter), 도메인(domain), 라벨(label), 상태(test_status)로 필터링할 수 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "filter": {
                        "type": "string",
                        "description": "특정 alias/태그로 서브그래프 필터링 (선택사항)"
                    },
                    "domain": {
                        "type": "string",
                        "description": "특정 도메인 그룹으로 필터링 (선택사항, 예: '전투', '상점')"
                    },
                    "label": {
                        "type": "string",
                        "description": f"노드 라벨로 필터링 (선택사항, {OFFICIAL_NODE_LABELS_DESC})"
                    },
                    "test_status": {
                        "type": "string",
                        "enum": ["Untested", "Passed", "Failed", "Blocked"],
                        "description": "테스트 상태로 필터링 (선택사항)"
                    }
                }
            }
        ),
        Tool(
            name="create_node",
            description="새 노드를 생성합니다. label은 공식 9종 노드 유형(Feature, Screen, Popup, Component, Content, System, Data, TestCase, Node), name은 구체적 이름입니다. 선택적으로 domain, test_status, 전역 여부(is_global), 설명(description), 내부 체크리스트(checklist)를 생성 시점에 함께 지정할 수 있습니다. (수십 개 이상의 다중 노드·엣지를 한 번에 만들 때는 batch_create_subgraph를 사용하세요.)",
            inputSchema={
                "type": "object",
                "properties": {
                    "label": {
                        "type": "string",
                        "description": f"노드 유형 ({OFFICIAL_NODE_LABELS_DESC})"
                    },
                    "name": {
                        "type": "string",
                        "description": "노드 이름 (예: LOGIN, DASHBOARD)"
                    },
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "별칭/태그 목록 (선택사항)"
                    },
                    "test_status": {
                        "type": "string",
                        "enum": ["Untested", "Passed", "Failed", "Blocked"],
                        "description": "초기 테스트 상태 (선택사항, 기본값: Untested)",
                        "default": "Untested"
                    },
                    "is_global": {
                        "type": "boolean",
                        "description": "전역 공통 노드(배지) 여부 (선택사항, 기본값: false)"
                    },
                    "domain": {
                        "type": "string",
                        "description": "도메인 그룹 이름 (선택사항, 예: '전투', '상점', '공통 UI')"
                    },
                    "description": {
                        "type": "string",
                        "description": "노드/기능 설명 또는 전역 배지 검증 가이드 (선택사항)"
                    },
                    "checklist": {
                        "type": "array",
                        "description": "B안 노드 내부 체크리스트 항목 목록 (문자열 배열 또는 {id, text, status} 객체 배열)",
                        "items": {
                            "anyOf": [
                                {"type": "string"},
                                {
                                    "type": "object",
                                    "properties": {
                                        "id": {"type": "string"},
                                        "text": {"type": "string"},
                                        "status": {
                                            "type": "string",
                                            "enum": ["Untested", "Passed", "Failed", "Blocked"]
                                        }
                                    },
                                    "required": ["text"]
                                }
                            ]
                        }
                    }
                },
                "required": ["label", "name"]
            }
        ),
        Tool(
            name="create_edge",
            description="두 노드 사이에 엣지(연결)를 생성합니다. source와 target에는 노드 ID(elementId) 또는 고유 노드 이름(name)을 바로 지정할 수 있으며, 선택적으로 엣지 유형(type), 트리거 조건/액션명(action), 초기 테스트 상태(test_status)를 지정할 수 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "source": {
                        "type": "string",
                        "description": "출발 노드의 ID 또는 고유 노드 이름"
                    },
                    "target": {
                        "type": "string",
                        "description": "도착 노드의 ID 또는 고유 노드 이름"
                    },
                    "type": {
                        "type": "string",
                        "description": f"엣지 유형 ({OFFICIAL_EDGE_TYPES_DESC})",
                        "default": "Transition"
                    },
                    "action": {
                        "type": "string",
                        "description": "엣지 트리거 조건/액션명 (예: '결제하기 버튼 터치', '닫기 버튼 클릭')"
                    },
                    "test_status": {
                        "type": "string",
                        "enum": ["Untested", "Passed", "Failed", "Blocked"],
                        "description": "초기 테스트 상태 (선택사항, 기본값: Untested)",
                        "default": "Untested"
                    }
                },
                "required": ["source", "target"]
            }
        ),
        Tool(
            name="create_path",
            description="여러 노드를 순서대로 연결하는 경로를 한 번에 만듭니다 (예: A → B → C). 노드 ID 또는 고유 노드 이름 배열을 받아 순서대로 엣지를 생성하며, 단계별 액션명(actions) 배열도 함께 지정할 수 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "node_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "순서대로 연결할 노드 ID 또는 고유 노드 이름 배열 (최소 2개)",
                        "minItems": 2
                    },
                    "type": {
                        "type": "string",
                        "description": f"엣지 유형 ({OFFICIAL_EDGE_TYPES_DESC})",
                        "default": "Transition"
                    },
                    "actions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "각 구간 엣지에 부여할 트리거 액션명 배열 (선택사항, 길이: len(node_ids)-1)"
                    }
                },
                "required": ["node_ids"]
            }
        ),
        Tool(
            name="batch_create_subgraph",
            description="다수의 노드와 엣지를 단 1회 호출로 일괄 생성·연결합니다. 각 노드의 로컬 참조 키(ref 또는 name)를 같은 요청의 edges에서 바로 source/target으로 참조할 수 있으며, 기존 허브/전역 배지 노드도 이름으로 재사용·연결할 수 있어 도메인 단위(10~100개 노드) 그래프 구축에 최적화되어 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "default_domain": {
                        "type": "string",
                        "description": "배치 내 노드들에 공통 적용할 기본 도메인 이름 (선택사항, 예: '전투', '상점')"
                    },
                    "nodes": {
                        "type": "array",
                        "description": "생성(또는 기존 이름 재사용)할 노드 목록",
                        "items": {
                            "type": "object",
                            "properties": {
                                "ref": {
                                    "type": "string",
                                    "description": "같은 배치의 edges에서 참조할 임시 로컬 키 (생략 시 name 사용)"
                                },
                                "label": {
                                    "type": "string",
                                    "description": f"노드 유형 ({OFFICIAL_NODE_LABELS_DESC})",
                                    "default": "Feature"
                                },
                                "name": {
                                    "type": "string",
                                    "description": "노드 이름"
                                },
                                "aliases": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "별칭/태그 목록 (선택사항)"
                                },
                                "domain": {
                                    "type": "string",
                                    "description": "개별 노드의 도메인 이름 (미지정 시 default_domain 적용)"
                                },
                                "is_global": {
                                    "type": "boolean",
                                    "description": "전역 공통 배지 노드 여부 (기본값: false)"
                                },
                                "description": {
                                    "type": "string",
                                    "description": "노드 설명 (선택사항)"
                                },
                                "test_status": {
                                    "type": "string",
                                    "enum": ["Untested", "Passed", "Failed", "Blocked"],
                                    "default": "Untested"
                                },
                                "checklist": {
                                    "type": "array",
                                    "description": "내부 체크리스트 항목 배열 (문자열 또는 {id, text, status} 객체)",
                                    "items": {
                                        "anyOf": [
                                            {"type": "string"},
                                            {
                                                "type": "object",
                                                "properties": {
                                                    "id": {"type": "string"},
                                                    "text": {"type": "string"},
                                                    "status": {
                                                        "type": "string",
                                                        "enum": ["Untested", "Passed", "Failed", "Blocked"]
                                                    }
                                                },
                                                "required": ["text"]
                                            }
                                        ]
                                    }
                                },
                                "reuse_if_exists": {
                                    "type": "boolean",
                                    "description": "동일 이름의 노드가 이미 DB에 있으면 에러 대신 해당 노드를 재사용할지 여부 (기본값: true)",
                                    "default": True
                                }
                            },
                            "required": ["name"]
                        }
                    },
                    "edges": {
                        "type": "array",
                        "description": "생성할 엣지 목록 (source/target에 배치 내 ref, 노드 이름, 또는 기존 elementId 지정 가능)",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {
                                    "type": "string",
                                    "description": "출발 노드의 ref, 고유 이름, 또는 elementId"
                                },
                                "target": {
                                    "type": "string",
                                    "description": "도착 노드의 ref, 고유 이름, 또는 elementId"
                                },
                                "type": {
                                    "type": "string",
                                    "description": f"엣지 유형 ({OFFICIAL_EDGE_TYPES_DESC})",
                                    "default": "Transition"
                                },
                                "action": {
                                    "type": "string",
                                    "description": "트리거 조건/액션명 (선택사항)"
                                },
                                "test_status": {
                                    "type": "string",
                                    "enum": ["Untested", "Passed", "Failed", "Blocked"],
                                    "default": "Untested"
                                },
                                "skip_if_exists": {
                                    "type": "boolean",
                                    "description": "동일 (source, target, type, action) 엣지가 이미 있으면 중복 생성을 건너뛸지 여부 (기본값: true)",
                                    "default": True
                                }
                            },
                            "required": ["source", "target"]
                        }
                    }
                }
            }
        ),
        Tool(
            name="mark_status",
            description="단일 노드 또는 엣지의 테스트 상태를 변경합니다 (Passed, Failed, Blocked, Untested). 노드의 경우 target_id에 elementId 또는 고유 노드 이름을 지정할 수 있습니다. (여러 대상을 한꺼번에 변경할 때는 batch_mark_status를 사용하세요.)",
            inputSchema={
                "type": "object",
                "properties": {
                    "target_type": {
                        "type": "string",
                        "enum": ["node", "edge"],
                        "description": "대상 유형"
                    },
                    "target_id": {
                        "type": "string",
                        "description": "노드 ID(또는 고유 노드 이름) 또는 엣지 ID"
                    },
                    "status": {
                        "type": "string",
                        "enum": ["Passed", "Failed", "Blocked", "Untested"],
                        "description": "설정할 테스트 상태"
                    },
                    "is_manual_override": {
                        "type": "boolean",
                        "description": "수동 고정 여부 (자동 합성에 의해 덮어쓰기 방지)"
                    },
                    "override_reason": {
                        "type": "string",
                        "description": "수동 고정 사유 또는 비고 메모"
                    }
                },
                "required": ["target_type", "target_id", "status"]
            }
        ),
        Tool(
            name="batch_mark_status",
            description="여러 노드 또는 엣지의 테스트 상태를 단 1회 호출로 일괄 변경하고 연쇄 전파(Depends_On 차단, Tests 롤업)를 수행합니다. 동일 상태로 일괄 마킹할 때는 target_ids + status를, 항목마다 다른 상태로 마킹할 때는 updates 배열을 사용하세요.",
            inputSchema={
                "type": "object",
                "properties": {
                    "target_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "동일 상태로 일괄 변경할 노드 ID(또는 고유 노드 이름) / 엣지 ID 목록 (선택사항)"
                    },
                    "target_type": {
                        "type": "string",
                        "enum": ["node", "edge"],
                        "description": "target_ids 사용 시 대상 유형 (기본값: node)",
                        "default": "node"
                    },
                    "status": {
                        "type": "string",
                        "enum": ["Passed", "Failed", "Blocked", "Untested"],
                        "description": "target_ids 사용 시 일괄 적용할 테스트 상태"
                    },
                    "is_manual_override": {
                        "type": "boolean",
                        "description": "target_ids 사용 시 수동 고정 여부 (선택사항)"
                    },
                    "override_reason": {
                        "type": "string",
                        "description": "target_ids 사용 시 수동 고정 사유 (선택사항)"
                    },
                    "updates": {
                        "type": "array",
                        "description": "개별 항목마다 서로 다른 상태/유형을 지정할 때 사용하는 업데이트 배열 (선택사항)",
                        "items": {
                            "type": "object",
                            "properties": {
                                "target_type": {
                                    "type": "string",
                                    "enum": ["node", "edge"],
                                    "default": "node"
                                },
                                "target_id": {
                                    "type": "string",
                                    "description": "노드 ID(또는 고유 노드 이름) 또는 엣지 ID"
                                },
                                "status": {
                                    "type": "string",
                                    "enum": ["Passed", "Failed", "Blocked", "Untested"]
                                },
                                "is_manual_override": {"type": "boolean"},
                                "override_reason": {"type": "string"}
                            },
                            "required": ["target_id", "status"]
                        }
                    }
                }
            }
        ),
        Tool(
            name="ask_test_status",
            description="특정 노드의 테스트 완료 여부, 상태, 수동 오버라이드 사유, 들어오는 엣지 분포 및 블로커 원인을 질의합니다. (예: '타이틀 화면 테스트 해봤어?')",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "조회할 노드 이름 또는 ID"
                    }
                },
                "required": ["query"]
            }
        ),
        Tool(
            name="get_impact_scope",
            description="특정 기능이 변경되었을 때 하류 방향으로 영향을 받는 화면/기능 목록과 추천 회귀 테스트 범위를 계산합니다. (예: '로그인이 바뀌었는데 어디까지 다시 테스트해야 해?')",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "변경된 노드 이름 또는 ID"
                    }
                },
                "required": ["query"]
            }
        ),
        Tool(
            name="audit_cross_cutting",
            description="다국어(i18n), 화면비(Aspect Ratio), 사운드 등 전체 UI(또는 특정 화면 scope_root_id / 특정 도메인 domain 범위)에 걸친 필수 횡단 관심사의 적용 여부를 감사하고 누락된 화면(Gap)을 찾습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "aspect": {
                        "type": "string",
                        "description": "감사할 횡단 관심사 키워드 (예: '다국어', '화면비', '사운드', 'Localization', 'i18n')"
                    },
                    "scope_root_id": {
                        "type": "string",
                        "description": "(선택) 특정 화면(Screen/Container) 및 하위 Contains 자식 범위로 한정할 루트 노드 ID 또는 이름"
                    },
                    "domain": {
                        "type": "string",
                        "description": "(선택) 특정 도메인 그룹(예: '전투', '상점') 노드로 감사 대상을 한정"
                    }
                },
                "required": ["aspect"]
            }
        ),
        Tool(
            name="get_next_test_targets",
            description="선행 의존성이 모두 Passed되어 지금 즉시 테스트를 시작할 수 있는 Untested 노드들을 추천합니다. 선택적으로 특정 도메인(domain) 내의 테스트 대상만 추천받을 수 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "domain": {
                        "type": "string",
                        "description": "(선택) 특정 도메인 그룹으로 추천 대상 한정 (예: '전투', '상점')"
                    }
                }
            }
        ),
        Tool(
            name="delete_node",
            description="노드를 삭제합니다. 연결된 엣지도 함께 삭제됩니다. node_id에 elementId 또는 고유 노드 이름을 지정할 수 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "삭제할 노드의 ID 또는 고유 노드 이름"
                    }
                },
                "required": ["node_id"]
            }
        ),
        Tool(
            name="delete_edge",
            description="엣지(연결)를 삭제합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "edge_id": {
                        "type": "string",
                        "description": "삭제할 엣지의 ID"
                    }
                },
                "required": ["edge_id"]
            }
        ),
        Tool(
            name="find_node",
            description="이름(name), 별칭(aliases), 도메인(domain), 테스트 상태(test_status), 라벨(label), 전역 여부(is_global) 조건으로 노드를 검색합니다. name을 생략하거나 '*'로 주면 도메인/상태/라벨 조건만으로 조회할 수 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "검색할 노드 이름 또는 별칭 (부분 일치, 전체 조회 시 '*' 또는 생략)"
                    },
                    "domain": {
                        "type": "string",
                        "description": "도메인 그룹 필터 (선택사항, 예: '전투', '성장', '상점')"
                    },
                    "test_status": {
                        "type": "string",
                        "enum": ["Untested", "Passed", "Failed", "Blocked"],
                        "description": "테스트 상태 필터 (선택사항)"
                    },
                    "label": {
                        "type": "string",
                        "description": f"노드 라벨 필터 (선택사항, {OFFICIAL_NODE_LABELS_DESC})"
                    },
                    "is_global": {
                        "type": "boolean",
                        "description": "전역 노드(is_global=true)만 검색할지 여부 (선택사항)"
                    },
                    "include_details": {
                        "type": "boolean",
                        "description": "프로퍼티(도메인 등) 및 체크리스트 요약 정보를 결과에 포함할지 여부 (기본값: true)",
                        "default": True
                    }
                }
            }
        ),
        Tool(
            name="get_node_details",
            description="특정 노드의 상세 메타데이터(도메인, 프로퍼티, 전역 여부 is_global, 체크리스트) 및 연결된 모든 진입/진출 엣지, 부모/자식 노드를 일목요연하게 조회합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "조회할 노드의 ID(elementId) 또는 이름(name, 부분 일치 지원)"
                    }
                },
                "required": ["query"]
            }
        ),
        Tool(
            name="get_coverage",
            description="현재 테스트 커버리지 통계를 조회합니다. 전체(및 도메인별 요약) 또는 특정 도메인(domain)의 노드/엣지 Passed, Failed, Blocked, Untested 집계를 반환합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "domain": {
                        "type": "string",
                        "description": "(선택) 특정 도메인 그룹의 커버리지만 조회할 때 지정 (예: '전투', '상점')"
                    }
                }
            }
        ),
        Tool(
            name="mark_node_modified",
            description="특정 기능/노드를 '스펙 변경됨(Modified)'으로 마킹하여 캔버스에서 맥동(.node-modified-pulse) 및 하류 영향 반경(.highlight-affected)을 활성화합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "스펙이 변경된 노드의 ID 또는 고유 노드 이름"
                    },
                    "note": {
                        "type": "string",
                        "description": "스펙 변경 사유 또는 회귀 테스트 메모 (선택사항)"
                    }
                },
                "required": ["node_id"]
            }
        ),
        Tool(
            name="acknowledge_node",
            description="변경된 노드의 회귀 검증을 완료하고 '변경 확인 완료(Acknowledge)' 처리하여 맥동 및 영향 반경 하이라이트를 해제합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "변경 확인을 완료할 노드의 ID 또는 고유 노드 이름"
                    }
                },
                "required": ["node_id"]
            }
        ),
        Tool(
            name="update_node",
            description="기존 노드의 이름(name), 라벨(label), 별칭(aliases), 도메인(domain), 설명(description) 및 내부 체크리스트(전체 교체·항목 추가·개별 항목 상태 변경)를 수정합니다. node_id에 elementId 또는 고유 노드 이름을 지정할 수 있습니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "수정할 노드의 ID 또는 고유 노드 이름"
                    },
                    "name": {
                        "type": "string",
                        "description": "변경할 노드 이름 (선택사항, 중복 이름 불가)"
                    },
                    "label": {
                        "type": "string",
                        "description": f"변경할 노드 라벨/유형 (선택사항, {OFFICIAL_NODE_LABELS_DESC})"
                    },
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "교체할 별칭/태그 목록 (선택사항)"
                    },
                    "domain": {
                        "type": "string",
                        "description": "설정할 도메인 그룹 이름 (빈 문자열 전달 시 해제, 선택사항)"
                    },
                    "description": {
                        "type": "string",
                        "description": "변경할 노드/기능 설명 (선택사항)"
                    },
                    "checklist": {
                        "type": "array",
                        "description": "체크리스트 전체 교체용 배열 (문자열 또는 {id, text, status} 객체 배열, 선택사항)",
                        "items": {
                            "anyOf": [
                                {"type": "string"},
                                {
                                    "type": "object",
                                    "properties": {
                                        "id": {"type": "string"},
                                        "text": {"type": "string"},
                                        "status": {
                                            "type": "string",
                                            "enum": ["Untested", "Passed", "Failed", "Blocked"]
                                        }
                                    },
                                    "required": ["text"]
                                }
                            ]
                        }
                    },
                    "append_checklist": {
                        "type": "array",
                        "description": "기존 체크리스트 뒤에 추가할 항목 배열 (선택사항)",
                        "items": {
                            "anyOf": [
                                {"type": "string"},
                                {
                                    "type": "object",
                                    "properties": {
                                        "id": {"type": "string"},
                                        "text": {"type": "string"},
                                        "status": {
                                            "type": "string",
                                            "enum": ["Untested", "Passed", "Failed", "Blocked"]
                                        }
                                    },
                                    "required": ["text"]
                                }
                            ]
                        }
                    },
                    "update_checklist_item": {
                        "type": "object",
                        "description": "기존 체크리스트의 특정 항목(id 또는 text 일치) 상태/문구를 개별 수정합니다 (선택사항)",
                        "properties": {
                            "target": {
                                "type": "string",
                                "description": "대상 체크리스트 항목의 id 또는 text"
                            },
                            "status": {
                                "type": "string",
                                "enum": ["Untested", "Passed", "Failed", "Blocked"]
                            },
                            "text": {
                                "type": "string",
                                "description": "수정할 체크리스트 문구 (선택사항)"
                            }
                        },
                        "required": ["target"]
                    }
                },
                "required": ["node_id"]
            }
        ),
        Tool(
            name="update_edge",
            description="기존 엣지(연결)의 관계 유형(type), 트리거 액션명(action), 테스트 상태(test_status)를 수정합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "edge_id": {
                        "type": "string",
                        "description": "수정할 엣지의 ID"
                    },
                    "type": {
                        "type": "string",
                        "description": f"변경할 엣지 유형 ({OFFICIAL_EDGE_TYPES_DESC})"
                    },
                    "action": {
                        "type": "string",
                        "description": "변경할 트리거 액션명"
                    },
                    "test_status": {
                        "type": "string",
                        "enum": ["Untested", "Passed", "Failed", "Blocked"],
                        "description": "변경할 테스트 상태"
                    }
                },
                "required": ["edge_id"]
            }
        ),
        Tool(
            name="clone_node",
            description="지정한 노드(및 직속 Contains/Has 자식 컴포넌트와 내부 엣지)를 새 해시태그로 일괄 복제하고 테스트 상태를 Untested로 초기화합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "node_id": {
                        "type": "string",
                        "description": "복제할 원본 노드의 ID 또는 이름"
                    },
                    "tag": {
                        "type": "string",
                        "description": "복제본에 부착할 구분 해시태그 (예: '#정예던전', 기본값: '#복사본')"
                    }
                },
                "required": ["node_id"]
            }
        ),
        Tool(
            name="list_presets",
            description="저장된 프리셋(샘플 데이터셋, 사용자 시나리오, 자동 백업) 목록을 조회합니다.",
            inputSchema={
                "type": "object",
                "properties": {}
            }
        ),
        Tool(
            name="load_preset",
            description="저장된 프리셋을 현재 Neo4j 그래프에 불러옵니다 (clean=true 시 기존 데이터를 자동 백업한 뒤 교체).",
            inputSchema={
                "type": "object",
                "properties": {
                    "preset_id": {
                        "type": "string",
                        "description": "불러올 프리셋 ID"
                    },
                    "clean": {
                        "type": "boolean",
                        "description": "기존 그래프를 비우고 새로 불러올지 여부 (기본값: false 병합 모드)",
                        "default": False
                    }
                },
                "required": ["preset_id"]
            }
        ),
        Tool(
            name="save_preset",
            description="현재 Neo4j 그래프 상태를 새 프리셋 JSON 파일로 저장합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "preset_id": {
                        "type": "string",
                        "description": "저장할 프리셋 ID (영문/숫자/밑줄/하이픈)"
                    },
                    "name": {
                        "type": "string",
                        "description": "프리셋 표시 이름"
                    },
                    "description": {
                        "type": "string",
                        "description": "프리셋 설명 (선택사항)"
                    }
                },
                "required": ["preset_id", "name"]
            }
        ),
        Tool(
            name="migrate_legacy_data",
            description="기존에 저장되어 있던 Neo4j 그래프의 구버전 라벨(Modal/API/UI_Element 등), 관계 타입(대문자 CONTAINS/HAS/RELATED 등), 체크리스트 레거시 포맷(checked 불리언), 동일 스코프 중복 이름을 현행 규격으로 호환 변환합니다 (변경 발생 시 사전 자동 백업 생성).",
            inputSchema={
                "type": "object",
                "properties": {
                    "dry_run": {
                        "type": "boolean",
                        "description": "true면 실제 DB를 수정하지 않고 변환 예정 내역만 미리 조회합니다 (기본값: false)",
                        "default": False
                    }
                }
            }
        ),
    ]


# ─── Tool Handlers ──────────────────────────────────────────────

@server.call_tool()
async def call_tool(name: str, arguments: dict):
    
    if name == "list_nodes":
        params = ""
        if arguments.get("filter"):
            encoded_filter = urllib.parse.quote(str(arguments["filter"]), safe="")
            params = f"?filter={encoded_filter}"
        data = _api("GET", f"/api/graph{params}")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
        
        # Format nodes for readability (with optional domain / label / test_status filtering & parent scope context)
        all_nodes = data.get("nodes", [])
        all_edges = data.get("edges", [])
        id_to_name = {n["id"]: n["name"] for n in all_nodes}
        parent_name_by_child: dict[str, str] = {}
        for e in all_edges:
            if str(e.get("type") or "").upper() in ("CONTAINS", "HAS"):
                p_name = id_to_name.get(e.get("source"))
                if p_name and e.get("target"):
                    parent_name_by_child[e["target"]] = p_name

        domain_filter = (arguments.get("domain") or "").strip().lower()
        label_filter = (arguments.get("label") or "").strip().lower()
        status_filter = (arguments.get("test_status") or "").strip()

        if domain_filter or label_filter or status_filter:
            nodes = []
            for n in all_nodes:
                props = n.get("properties") or {}
                n_domain = str(props.get("domain") or "").strip().lower()
                if domain_filter and n_domain != domain_filter:
                    continue
                if label_filter and str(n.get("label") or "").strip().lower() != label_filter:
                    continue
                if status_filter and str(n.get("test_status") or "Untested") != status_filter:
                    continue
                nodes.append(n)
            matched_ids = {n["id"] for n in nodes}
            edges = [
                e for e in all_edges
                if e.get("source") in matched_ids or e.get("target") in matched_ids
            ]
        else:
            nodes = all_nodes
            edges = all_edges

        lines = [f"=== 노드 {len(nodes)}개, 엣지 {len(edges)}개 ===\n"]
        
        lines.append("## 노드 목록")
        for n in nodes:
            status_icon = {"Passed": "✅", "Failed": "❌", "Blocked": "🟡", "Untested": "⬜"}.get(n.get("test_status"), "⬜")
            props = n.get("properties") or {}
            p_name = parent_name_by_child.get(n["id"])
            parent_tag = f" [소속: {p_name}]" if p_name else ""
            n_domain = str(props.get("domain") or "").strip()
            domain_tag = f" [도메인: {n_domain}]" if n_domain else ""
            raw_is_global = props.get("is_global", n.get("is_global", "false"))
            global_tag = " [🌐 Global]" if str(raw_is_global).lower() == "true" else ""
            aliases_str = ", ".join(n.get("aliases", []))
            lines.append(f"  {status_icon} [{n['label']}] {n['name']}{parent_tag}{domain_tag}{global_tag}  (id: {n['id']})")
            if aliases_str:
                lines.append(f"      aliases: {aliases_str}")
        
        lines.append(f"\n## 엣지 목록")
        for e in edges:
            status_icon = {"Passed": "✅", "Failed": "❌", "Blocked": "🟡", "Untested": "⬜"}.get(e.get("test_status"), "⬜")
            src_name = id_to_name.get(e["source"], e["source"][:12])
            tgt_name = id_to_name.get(e["target"], e["target"][:12])
            act = e.get("action") or (e.get("properties") or {}).get("action")
            act_tag = f" ({act})" if act else ""
            lines.append(f"  {status_icon} {src_name} ──{e['type']}{act_tag}──▶ {tgt_name}  (id: {e['id']})")
        
        return [TextContent(type="text", text="\n".join(lines))]
    
    elif name == "create_node":
        props: dict = {}
        if "is_global" in arguments and arguments["is_global"] is not None:
            props["is_global"] = "true" if bool(arguments["is_global"]) else "false"
        if arguments.get("domain") is not None and str(arguments["domain"]).strip():
            props["domain"] = str(arguments["domain"]).strip()
        if "checklist" in arguments and isinstance(arguments["checklist"], list):
            props["checklist"] = _normalize_checklist(arguments["checklist"])

        explicit_status = arguments.get("test_status")
        if not explicit_status and props.get("checklist"):
            statuses = [c.get("status", "Untested") for c in props["checklist"]]
            if "Failed" in statuses:
                explicit_status = "Failed"
            elif "Blocked" in statuses:
                explicit_status = "Blocked"
            elif all(s == "Passed" for s in statuses):
                explicit_status = "Passed"

        body: dict = {
            "label": arguments["label"],
            "name": arguments["name"],
            "aliases": arguments.get("aliases", []),
            "test_status": explicit_status or "Untested",
            "properties": props,
        }
        if arguments.get("description") is not None:
            body["description"] = arguments["description"]

        result = _api("POST", "/api/nodes", body)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        return [TextContent(type="text", text=f"노드 생성 완료. ID: {result}")]
    
    elif name == "create_edge":
        body: dict = {
            "source": arguments["source"],
            "target": arguments["target"],
            "type": arguments.get("type") or "Transition",
            "test_status": arguments.get("test_status") or "Untested",
            "properties": {},
        }
        if arguments.get("action") is not None:
            body["action"] = arguments["action"]

        result = _api("POST", "/api/edges", body)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        return [TextContent(type="text", text=f"엣지 생성 완료. ID: {result}")]
    
    elif name == "create_path":
        raw_node_refs = arguments["node_ids"]
        edge_type = arguments.get("type", "Transition")
        actions = arguments.get("actions") if isinstance(arguments.get("actions"), list) else None
        
        if len(raw_node_refs) < 2:
            return [TextContent(type="text", text="Error: 최소 2개의 노드 ID가 필요합니다.")]
        
        # Get node names for display & automatic unique/scoped-name resolution ('부모 > 자식' / '도메인:이름')
        data = _api("GET", "/api/graph")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        id_to_name = {}
        exact_name_to_nodes: dict[str, list[dict]] = {}
        lower_to_candidates: dict[str, list[dict]] = {}
        parent_child_lower: dict[tuple, list[dict]] = {}
        domain_name_lower: dict[tuple, list[dict]] = {}
        parent_name_by_child: dict[str, str] = {}
        if isinstance(data, dict):
            all_g_nodes = data.get("nodes", [])
            all_g_edges = data.get("edges", [])
            for n in all_g_nodes:
                nid = n.get("id")
                nname = n.get("name")
                if nid:
                    id_to_name[nid] = nname or nid
            for e in all_g_edges:
                if str(e.get("type") or "").upper() in ("CONTAINS", "HAS"):
                    pname = id_to_name.get(e.get("source"))
                    if pname and e.get("target"):
                        parent_name_by_child[e["target"]] = pname
            for n in all_g_nodes:
                nid = n.get("id")
                nname = n.get("name")
                if nid and isinstance(nname, str) and nname.strip():
                    exact_name_to_nodes.setdefault(nname, []).append(n)
                    lower_to_candidates.setdefault(nname.lower(), []).append(n)
                    pname = parent_name_by_child.get(nid)
                    if pname:
                        parent_child_lower.setdefault((pname.lower(), nname.lower()), []).append(n)
                    ndom = str((n.get("properties") or {}).get("domain") or "").strip()
                    if ndom:
                        domain_name_lower.setdefault((ndom.lower(), nname.lower()), []).append(n)

        resolved_ids: list[str] = []
        for raw_ref in raw_node_refs:
            ref = str(raw_ref).strip()
            if ref in id_to_name:
                resolved_ids.append(ref)
                continue
            scoped_cands: list[dict] | None = None
            if ">" in ref:
                p_part, c_part = [x.strip() for x in ref.split(">", 1)]
                if p_part and c_part:
                    scoped_cands = parent_child_lower.get((p_part.lower(), c_part.lower()), [])
            elif ":" in ref:
                d_part, n_part = [x.strip() for x in ref.split(":", 1)]
                if d_part and n_part and (d_part.lower(), n_part.lower()) in domain_name_lower:
                    scoped_cands = domain_name_lower.get((d_part.lower(), n_part.lower()), [])

            if scoped_cands is not None:
                if len(scoped_cands) == 1:
                    resolved_ids.append(scoped_cands[0]["id"])
                    continue
                elif len(scoped_cands) > 1:
                    cand_str = ", ".join(f"{c.get('name')} (id: {c.get('id')})" for c in scoped_cands[:5])
                    return [TextContent(type="text", text=f"Error: '{ref}' 경로와 일치하는 노드가 여러 개입니다: {cand_str}")]

            exact_cands = exact_name_to_nodes.get(ref, [])
            if len(exact_cands) == 1:
                resolved_ids.append(exact_cands[0]["id"])
            else:
                cands = exact_cands if len(exact_cands) > 1 else lower_to_candidates.get(ref.lower(), [])
                if len(cands) == 1:
                    resolved_ids.append(cands[0]["id"])
                elif len(cands) > 1:
                    cand_str = ", ".join(
                        f"{parent_name_by_child.get(c.get('id')) + ' > ' if parent_name_by_child.get(c.get('id')) else ''}{c.get('name')} (id: {c.get('id')})"
                        for c in cands[:5]
                    )
                    return [TextContent(type="text", text=f"Error: '{ref}' 이름의 노드가 여러 개입니다. '부모 > 자식', '도메인:이름', 또는 정확한 노드 ID를 지정하세요: {cand_str}")]
                else:
                    resolved_ids.append(ref)
        
        results = []
        for i in range(len(resolved_ids) - 1):
            src = resolved_ids[i]
            tgt = resolved_ids[i + 1]
            body = {
                "source": src,
                "target": tgt,
                "type": edge_type,
                "test_status": "Untested",
                "properties": {}
            }
            if actions and i < len(actions) and actions[i] is not None and str(actions[i]).strip():
                body["action"] = str(actions[i]).strip()
            edge_id = _api("POST", "/api/edges", body)
            src_name = id_to_name.get(src, src[:12])
            tgt_name = id_to_name.get(tgt, tgt[:12])
            if _is_error(edge_id):
                results.append(f"  ❌ {src_name} ──{edge_type}──▶ {tgt_name} 실패: {edge_id}")
                failed_display = " → ".join(id_to_name.get(nid, nid[:12]) for nid in resolved_ids)
                header = f"Error: 경로 생성 중 오류 발생 ({failed_display}):\n"
                return [TextContent(type="text", text=header + "\n".join(results))]
            results.append(f"  ✅ {src_name} ──{edge_type}──▶ {tgt_name} (edge: {edge_id})")
        
        path_display = " → ".join(id_to_name.get(nid, nid[:12]) for nid in resolved_ids)
        header = f"경로 생성 완료: {path_display}\n엣지 {len(results)}개 생성:\n"
        return [TextContent(type="text", text=header + "\n".join(results))]

    elif name == "batch_create_subgraph":
        raw_nodes = arguments.get("nodes") if isinstance(arguments.get("nodes"), list) else []
        raw_edges = arguments.get("edges") if isinstance(arguments.get("edges"), list) else []
        if not raw_nodes and not raw_edges:
            return [TextContent(type="text", text="Error: 일괄 생성할 nodes 또는 edges를 최소 1개 이상 지정해야 합니다.")]

        norm_nodes = []
        for n_item in raw_nodes:
            if not isinstance(n_item, dict) or not str(n_item.get("name") or "").strip():
                return [TextContent(type="text", text="Error: nodes의 모든 항목은 비어 있지 않은 name을 포함해야 합니다.")]
            entry = dict(n_item)
            entry["label"] = str(n_item.get("label") or "Feature")
            entry["name"] = str(n_item["name"]).strip()
            if isinstance(n_item.get("checklist"), list):
                entry["checklist"] = _normalize_checklist(n_item["checklist"])
            norm_nodes.append(entry)

        payload: dict = {
            "nodes": norm_nodes,
            "edges": raw_edges,
        }
        if arguments.get("default_domain") is not None and str(arguments["default_domain"]).strip():
            payload["default_domain"] = str(arguments["default_domain"]).strip()

        result = _api("POST", "/api/batch/subgraph", payload)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        if not isinstance(result, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {result}")]

        lines = [
            "🚀 서브그래프 일괄 생성 완료",
            f"• 노드: 신규 {result.get('nodes_created', 0)}개 생성 / 기존 {result.get('nodes_reused', 0)}개 재사용",
            f"• 엣지: 신규 {result.get('edges_created', 0)}개 생성 / 기존 {result.get('edges_reused', 0)}개 스킵",
        ]
        id_map = result.get("node_id_map") or {}
        if id_map:
            preview_items = list(id_map.items())[:15]
            lines.append("• 참조 매핑(ref/name → ID):")
            for k, v in preview_items:
                lines.append(f"  - {k}: {v}")
            if len(id_map) > 15:
                lines.append(f"  ... 외 {len(id_map) - 15}개")
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "batch_mark_status":
        updates_payload: list[dict] = []
        if isinstance(arguments.get("updates"), list):
            for u in arguments["updates"]:
                if not isinstance(u, dict) or not u.get("target_id") or not u.get("status"):
                    return [TextContent(type="text", text="Error: updates의 각 항목에는 target_id와 status가 필요합니다.")]
                item: dict = {
                    "target_type": u.get("target_type") or "node",
                    "target_id": str(u["target_id"]),
                    "status": u["status"],
                }
                if u.get("is_manual_override") is not None:
                    item["is_manual_override"] = bool(u["is_manual_override"])
                if u.get("override_reason") is not None:
                    item["override_reason"] = str(u["override_reason"])
                updates_payload.append(item)

        if isinstance(arguments.get("target_ids"), list) and arguments["target_ids"]:
            shared_status = arguments.get("status")
            if not shared_status:
                return [TextContent(type="text", text="Error: target_ids를 사용할 때는 일괄 적용할 status를 함께 지정해야 합니다.")]
            shared_type = arguments.get("target_type") or "node"
            if shared_type not in ("node", "edge"):
                return [TextContent(type="text", text=f"Error: 지원되지 않는 target_type입니다: '{shared_type}'")]
            for tid in arguments["target_ids"]:
                item = {
                    "target_type": shared_type,
                    "target_id": str(tid),
                    "status": shared_status,
                }
                if arguments.get("is_manual_override") is not None:
                    item["is_manual_override"] = bool(arguments["is_manual_override"])
                if arguments.get("override_reason") is not None:
                    item["override_reason"] = str(arguments["override_reason"])
                updates_payload.append(item)

        if not updates_payload:
            return [TextContent(type="text", text="Error: 상태를 변경할 대상(target_ids 또는 updates)을 지정하세요.")]

        result = _api("POST", "/api/batch/status", {"updates": updates_payload})
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        if not isinstance(result, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {result}")]

        return [TextContent(
            type="text",
            text=(
                f"✅ 일괄 상태 변경 처리 완료: 노드 {result.get('updated_nodes', 0)}개, "
                f"엣지 {result.get('updated_edges', 0)}개 갱신됨"
            ),
        )]
    
    elif name == "mark_status":
        target_type = arguments["target_type"]
        target_id = str(arguments["target_id"])
        status = arguments["status"]
        is_override = arguments.get("is_manual_override")
        override_reason = arguments.get("override_reason")
        
        body = {"test_status": status}
        if is_override is not None:
            body["is_manual_override"] = is_override
        if override_reason is not None:
            body["override_reason"] = override_reason
            
        encoded_id = urllib.parse.quote(target_id, safe="")
        if target_type == "node":
            result = _api("PUT", f"/api/nodes/{encoded_id}", body)
        elif target_type == "edge":
            result = _api("PUT", f"/api/edges/{encoded_id}", body)
        else:
            return [TextContent(type="text", text=f"Error: 지원되지 않는 target_type입니다: '{target_type}' (node 또는 edge여야 합니다.)")]
        
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        
        icon = {"Passed": "✅", "Failed": "❌", "Blocked": "🟡", "Untested": "⬜"}.get(status, "")
        override_msg = f" (📌 수동 고정: {override_reason})" if override_reason else ""
        return [TextContent(type="text", text=f"{icon} {target_type} ({target_id}) → {status} 처리 완료{override_msg}")]

    elif name == "ask_test_status":
        query = arguments["query"]
        data = _api("GET", f"/api/qa/status-summary?q={urllib.parse.quote(str(query), safe='')}")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
        
        status_icons = {
            "Passed": "✅ 검증 완료 (Passed)",
            "Failed": "❌ 결함 발생 (Failed)",
            "Blocked": "🟡 차단됨 (Blocked)",
            "Untested": "⬜ 미검증 (Untested)"
        }
        status_str = status_icons.get(data.get("test_status"), data.get("test_status"))
        
        lines = [
            f"🔍 [{data.get('label')}] '{data.get('name')}' 테스트 상태 브리핑",
            f"• 현재 상태: {status_str}"
        ]
        if data.get("domain"):
            lines.append(f"• 도메인: {data['domain']}")
        
        if data.get("is_manual_override"):
            lines.append(f"• 📌 수동 고정(Manual Override) 적용됨: \"{data.get('override_reason') or '사유 미작성'}\"")
            
        if data.get("description"):
            lines.append(f"• 기능 설명: {data['description']}")


            
        # 들어오는 선행 조건 분포
        in_stats = data.get("incoming_statuses", {})
        if in_stats:
            in_summary = ", ".join([f"{k}: {v}개" for k, v in in_stats.items()])
            lines.append(f"• 선행 조건({sum(in_stats.values())}개) 현황: {in_summary}")
        else:
            lines.append("• 선행 조건: 없음 (최상위 진입점 화면)")
            
        # 차단/결함 원인 추적
        rc = data.get("root_cause")
        if rc:
            lines.append(f"\n🚨 근본 원인(Root Cause):")
            lines.append(f"  - 원인: {rc['reason']}")
            lines.append(f"  - 결함 경로: {' → '.join(rc['path'])}")
            
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "get_impact_scope":
        query = arguments["query"]
        data = _api("GET", f"/api/qa/impact-scope?q={urllib.parse.quote(str(query), safe='')}")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
            
        changed_name = data.get("changed_node_name", query)
        total_impacted = data.get("total_impacted_nodes", 0)
        scope = data.get("recommended_regression_scope", [])
        
        lines = [
            f"⚡ 변경 영향도 분석 리포트: '{changed_name}'",
            f"• 총 영향을 받는 하류(Downstream) 노드: {total_impacted}개",
            f"• 총 영향 엣지: {len(data.get('impacted_edges', []))}개",
            f"\n🎯 권장 회귀 테스트 범위 (Regression Scope):"
        ]
        
        if scope:
            for s in scope:
                lines.append(f"  - {s}")
        else:
            lines.append("  (하류에 연결된 후속 화면/기능이 없습니다. 단일 기능 검증으로 충분합니다.)")
            
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "audit_cross_cutting":
        aspect = arguments["aspect"]
        scope_root_id = (arguments.get("scope_root_id") or "").strip()
        domain_filter = (arguments.get("domain") or "").strip()
        qs = f"aspect={urllib.parse.quote(str(aspect), safe='')}"
        if scope_root_id:
            qs += f"&scope_root_id={urllib.parse.quote(str(scope_root_id), safe='')}"
        if domain_filter:
            qs += f"&domain={urllib.parse.quote(str(domain_filter), safe='')}"
        data = _api("GET", f"/api/qa/audit-cross-cutting?{qs}")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
            
        domain_title = f" [도메인: {domain_filter}]" if domain_filter else ""
        lines = [
            f"📋 횡단 관심사 전수 감사(Audit): '{data.get('aspect_queried')}'{domain_title}",
            f"• 대상 화면/기능: 총 {data.get('total_screens_features')}개",
            f"• 적용 커버리지: {data.get('coverage_rate')}%",
            f"• 요약: {data.get('gap_summary')}\n"
        ]
        
        missing = data.get("missing_nodes", [])
        if missing:
            lines.append("⚠️ 누락된 사각지대(Gap) 노드 목록:")
            for m in missing:
                m_dom = f" [도메인: {m['domain']}]" if m.get("domain") else ""
                lines.append(f"  - [{m['label']}] {m['name']}{m_dom} (id: {m['id']})")
            lines.append("\n💡 조치 권장: 위 화면들에 해당 관심사(배지/속성)를 추가 검증 항목으로 연결하세요.")
        else:
            lines.append("🎉 축하합니다! 모든 대상 노드에 완벽하게 대응되어 있습니다.")
            
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "get_next_test_targets":
        domain_filter = (arguments.get("domain") or "").strip()
        next_path = "/api/qa/next-targets"
        if domain_filter:
            next_path += f"?domain={urllib.parse.quote(str(domain_filter), safe='')}"
        data = _api("GET", next_path)
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, list):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
            
        ready_targets = [t for t in data if t.get("incoming_requirements_met")]
        waiting_targets = [t for t in data if not t.get("incoming_requirements_met")]
        
        domain_title = f" [도메인: {domain_filter}]" if domain_filter else ""
        lines = [f"🎯 다음 테스트 대상 추천 리포트{domain_title}\n"]
        lines.append(f"## 🟢 지금 즉시 테스트 가능 (Ready to Test): {len(ready_targets)}개")
        if ready_targets:
            for t in ready_targets:
                reasons = ", ".join(t.get("untested_reasons", []))
                dom_tag = f" [도메인: {t['domain']}]" if t.get("domain") else ""
                lines.append(f"  • [{t['label']}] {t['name']}{dom_tag}  ({reasons})")
        else:
            lines.append("  (현재 선행 조건을 모두 만족한 미검증 노드가 없습니다.)")
            
        if waiting_targets:
            lines.append(f"\n## ⏳ 선행 조건 미충족 대기 중 (Waiting): {len(waiting_targets)}개")
            for t in waiting_targets[:5]:
                reasons = ", ".join(t.get("untested_reasons", []))
                dom_tag = f" [도메인: {t['domain']}]" if t.get("domain") else ""
                lines.append(f"  • [{t['label']}] {t['name']}{dom_tag}  [대기 사유: {reasons}]")
            if len(waiting_targets) > 5:
                lines.append(f"  ... 외 {len(waiting_targets) - 5}개")
                
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "delete_node":
        node_id = str(arguments["node_id"])
        result = _api("DELETE", f"/api/nodes/{urllib.parse.quote(node_id, safe='')}")
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        return [TextContent(type="text", text=f"노드 삭제 완료: {node_id}")]
    
    elif name == "delete_edge":
        edge_id = str(arguments["edge_id"])
        result = _api("DELETE", f"/api/edges/{urllib.parse.quote(edge_id, safe='')}")
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        return [TextContent(type="text", text=f"엣지 삭제 완료: {edge_id}")]
    
    elif name == "find_node":
        raw_name_arg = arguments.get("name")
        raw_search = (str(raw_name_arg) if raw_name_arg is not None else "*").lower().strip()
        search = "" if raw_search == "*" else raw_search
        domain_filter = (arguments.get("domain") or "").strip().lower()
        status_filter = (arguments.get("test_status") or "").strip()
        label_filter = (arguments.get("label") or "").strip().lower()
        is_global_filter = arguments.get("is_global")
        include_details = arguments.get("include_details", True)

        data = _api("GET", "/api/graph")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
        
        all_g_nodes = data.get("nodes", [])
        all_g_edges = data.get("edges", [])
        id_to_name = {n["id"]: n.get("name", n["id"]) for n in all_g_nodes if n.get("id")}
        parent_name_by_child: dict[str, str] = {}
        for e in all_g_edges:
            if str(e.get("type") or "").upper() in ("CONTAINS", "HAS"):
                pname = id_to_name.get(e.get("source"))
                if pname and e.get("target"):
                    parent_name_by_child[e["target"]] = pname

        matches = []
        for n in all_g_nodes:
            n_name = str(n.get("name", "")).lower()
            n_aliases = [str(a).lower() for a in (n.get("aliases") or [])]
            if search and (search not in n_name and not any(search in a for a in n_aliases)):
                continue
            if label_filter and str(n.get("label", "")).lower() != label_filter:
                continue
            if status_filter and str(n.get("test_status") or "Untested") != status_filter:
                continue
            props = n.get("properties") or {}
            n_domain = str(props.get("domain") or "").strip()
            if domain_filter and n_domain.lower() != domain_filter:
                continue
            raw_is_global = props.get("is_global", n.get("is_global", "false"))
            node_is_global = str(raw_is_global).lower() == "true"
            if is_global_filter is not None and node_is_global != bool(is_global_filter):
                continue
            matches.append(n)

        if not matches:
            query_desc = arguments.get("name") or arguments.get("domain") or arguments.get("test_status") or "*"
            return [TextContent(type="text", text=f"'{query_desc}' 조건과 일치하는 노드가 없습니다.")]
        
        lines = [f"검색 결과: {len(matches)}개\n"]
        for n in matches:
            status_icon = {"Passed": "✅", "Failed": "❌", "Blocked": "🟡", "Untested": "⬜"}.get(n.get("test_status"), "⬜")
            props = n.get("properties") or {}
            p_name = parent_name_by_child.get(n["id"])
            parent_tag = f" [소속: {p_name}]" if p_name else ""
            n_domain = str(props.get("domain") or "").strip()
            domain_tag = f" [도메인: {n_domain}]" if n_domain else ""
            raw_is_global = props.get("is_global", n.get("is_global", "false"))
            node_is_global = str(raw_is_global).lower() == "true"
            global_tag = " [🌐 Global]" if node_is_global else ""
            lines.append(f"  {status_icon} [{n['label']}] {n['name']}{parent_tag}{domain_tag}{global_tag}")
            lines.append(f"      id: {n['id']}")
            if include_details:
                if p_name:
                    lines.append(f"      parent: {p_name}")
                if n_domain:
                    lines.append(f"      domain: {n_domain}")
                lines.append(f"      is_global: {str(node_is_global).lower()}")
                aliases = n.get("aliases") or []
                if aliases:
                    lines.append(f"      aliases: {json.dumps(aliases, ensure_ascii=False)}")
                checklist = props.get("checklist") if isinstance(props.get("checklist"), list) else []
                if checklist:
                    passed_cnt = sum(
                        1 for c in checklist
                        if isinstance(c, dict) and (c.get("status") == "Passed" or c.get("checked") is True)
                    )
                    lines.append(f"      checklist: {len(checklist)}개 ({passed_cnt}/{len(checklist)} 통과)")
                desc = props.get("description")
                if desc:
                    lines.append(f"      description: {desc}")
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "get_node_details":
        query = str(arguments["query"])
        data = _api("GET", f"/api/nodes/{urllib.parse.quote(query, safe='')}/details")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]

        status_icon = {"Passed": "✅", "Failed": "❌", "Blocked": "🟡", "Untested": "⬜"}.get(data.get("test_status"), "⬜")
        is_global = bool(data.get("is_global"))
        global_str = "✅ true (전역 노드 - 연결 시 배지로 자동 흡수)" if is_global else "❌ false (일반 캔버스 노드)"
        aliases = data.get("aliases") or []

        node_domain = data.get("domain") or (data.get("properties") or {}).get("domain")
        lines = [
            f"🔍 노드 상세 정보: [{data.get('label')}] {data.get('name')}",
            f"• 노드 ID: {data.get('id')}",
            f"• 라벨/유형: {data.get('label')}",
            f"• 도메인(Domain): {node_domain or '미지정'}",
            f"• 테스트 상태: {status_icon} {data.get('test_status')}",
            f"• 전역 여부(is_global): {global_str}",
            f"• 별칭(Aliases): {json.dumps(aliases, ensure_ascii=False)}",
        ]
        if data.get("is_manual_override"):
            lines.append(f"• 📌 수동 고정(Manual Override): true (사유: {data.get('override_reason') or '미작성'})")
        if data.get("description"):
            lines.append(f"• 기능 설명: {data.get('description')}")


        if data.get("is_modified"):
            lines.append(f"• ✨ 스펙 변경 여부(is_modified): true ({data.get('modified_note') or '메모 없음'})")

        parent = data.get("parent")
        if parent:
            lines.append(f"• 상위 부모(Parent Screen): [{parent.get('label')}] {parent.get('name')} (id: {parent.get('id')})")
        children = data.get("children") or []
        if children:
            child_names = ", ".join(f"[{c.get('label')}] {c.get('name')}" for c in children)
            lines.append(f"• 하위 컴포넌트(Children, 총 {len(children)}개): {child_names}")

        checklist = data.get("checklist") or []
        if checklist:
            passed_cnt = sum(
                1 for c in checklist
                if isinstance(c, dict) and (c.get("status") == "Passed" or c.get("checked") is True)
            )
            lines.append(f"\n📋 내부 체크리스트 ({passed_cnt}/{len(checklist)} 통과):")
            for item in checklist:
                if not isinstance(item, dict):
                    continue
                st = item.get("status") or ("Passed" if item.get("checked") is True else "Untested")
                mark = "[x]" if st == "Passed" else ("[!] " if st == "Failed" else ("[B] " if st == "Blocked" else "[ ]"))
                suffix = "" if st == "Passed" else f" ({st})"
                lines.append(f"  {mark} {item.get('text', '')}{suffix}")
        else:
            lines.append("\n📋 내부 체크리스트: 없음")

        in_edges = data.get("incoming_edges") or []
        lines.append(f"\n⬇️ 진입 엣지 (Incoming Edges, 총 {len(in_edges)}개):")
        if in_edges:
            for e in in_edges:
                act = e.get("action") or (e.get("properties") or {}).get("action")
                act_str = f"──(action: {act})──▶" if act else "──▶"
                lines.append(f"  - [{e.get('type')}] {e.get('source_name')} {act_str} (status: {e.get('test_status')}, id: {e.get('id')})")
        else:
            lines.append("  (없음)")

        out_edges = data.get("outgoing_edges") or []
        lines.append(f"\n⬆️ 진출 엣지 (Outgoing Edges, 총 {len(out_edges)}개):")
        if out_edges:
            for e in out_edges:
                act = e.get("action") or (e.get("properties") or {}).get("action")
                type_act = f"{e.get('type')}: {act}" if act else f"{e.get('type')}"
                lines.append(f"  - ──[{type_act}]──▶ {e.get('target_name')} (status: {e.get('test_status')}, id: {e.get('id')})")
        else:
            lines.append("  (없음)")

        return [TextContent(type="text", text="\n".join(lines))]
    
    elif name == "get_coverage":
        domain_filter = (arguments.get("domain") or "").strip()
        domain_lower = domain_filter.lower()
        data = _api("GET", "/api/graph")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
        
        all_nodes = data.get("nodes", [])
        all_edges = data.get("edges", [])

        if domain_lower:
            nodes = [
                n for n in all_nodes
                if str((n.get("properties") or {}).get("domain") or "").strip().lower() == domain_lower
            ]
            domain_node_ids = {n["id"] for n in nodes}
            edges = [
                e for e in all_edges
                if e.get("source") in domain_node_ids or e.get("target") in domain_node_ids
            ]
        else:
            nodes = all_nodes
            edges = all_edges
        
        node_stats = {"Passed": 0, "Failed": 0, "Blocked": 0, "Untested": 0}
        edge_stats = {"Passed": 0, "Failed": 0, "Blocked": 0, "Untested": 0}
        domain_breakdown: dict[str, dict[str, int]] = {}
        
        for n in nodes:
            s = n.get("test_status", "Untested")
            node_stats[s] = node_stats.get(s, 0) + 1
            if not domain_lower:
                n_dom = str((n.get("properties") or {}).get("domain") or "").strip()
                if n_dom:
                    bucket = domain_breakdown.setdefault(
                        n_dom, {"total": 0, "Passed": 0, "Failed": 0, "Blocked": 0, "Untested": 0}
                    )
                    bucket["total"] += 1
                    bucket[s] = bucket.get(s, 0) + 1
        for e in edges:
            s = e.get("test_status", "Untested")
            edge_stats[s] = edge_stats.get(s, 0) + 1
        
        total_nodes = len(nodes)
        total_edges = len(edges)
        node_pct = (node_stats["Passed"] / total_nodes * 100) if total_nodes > 0 else 0
        edge_pct = (edge_stats["Passed"] / total_edges * 100) if total_edges > 0 else 0
        
        title_suffix = f" [도메인: {domain_filter}]" if domain_filter else ""
        lines = [
            f"📊 테스트 커버리지 현황{title_suffix}\n",
            f"## 노드 ({total_nodes}개)",
            f"  ✅ Passed:   {node_stats['Passed']}  ({node_pct:.1f}%)",
            f"  ❌ Failed:   {node_stats['Failed']}",
            f"  🟡 Blocked:  {node_stats['Blocked']}",
            f"  ⬜ Untested: {node_stats['Untested']}",
            f"\n## 엣지 ({total_edges}개)",
            f"  ✅ Passed:   {edge_stats['Passed']}  ({edge_pct:.1f}%)",
            f"  ❌ Failed:   {edge_stats['Failed']}",
            f"  🟡 Blocked:  {edge_stats['Blocked']}",
            f"  ⬜ Untested: {edge_stats['Untested']}",
        ]
        if domain_breakdown:
            lines.append("\n## 🏷️ 도메인별 노드 진행률")
            for dom_name, b in sorted(domain_breakdown.items(), key=lambda kv: (-kv[1]["total"], kv[0])):
                dom_pct = (b["Passed"] / b["total"] * 100) if b["total"] > 0 else 0.0
                lines.append(
                    f"  • {dom_name} ({b['total']}개): "
                    f"✅ {b['Passed']} ({dom_pct:.1f}%) / ❌ {b['Failed']} / 🟡 {b['Blocked']} / ⬜ {b['Untested']}"
                )
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "mark_node_modified":
        node_id = str(arguments["node_id"])
        note = arguments.get("note")
        payload = {"note": str(note)} if note is not None else None
        result = _api("POST", f"/api/nodes/{urllib.parse.quote(node_id, safe='')}/mark-modified", payload)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        note_suffix = f" (사유: {note})" if note else ""
        return [TextContent(type="text", text=f"🟠 노드 ({node_id}) 스펙 변경(Modified) 마킹 완료{note_suffix}. 하류 영향 범위가 활성화되었습니다.")]

    elif name == "acknowledge_node":
        node_id = str(arguments["node_id"])
        result = _api("POST", f"/api/nodes/{urllib.parse.quote(node_id, safe='')}/acknowledge")
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        return [TextContent(type="text", text=f"✅ 노드 ({node_id}) 변경 확인 완료(Acknowledged). 영향 반경 하이라이트가 해제되었습니다.")]

    elif name == "update_node":
        node_id = str(arguments["node_id"])
        encoded_id = urllib.parse.quote(node_id, safe="")
        needs_props_merge = any(
            k in arguments and arguments[k] is not None
            for k in ("domain", "checklist", "append_checklist", "update_checklist_item")
        )
        body: dict = {}
        if arguments.get("name") is not None:
            body["name"] = str(arguments["name"])
        if arguments.get("label") is not None:
            body["label"] = str(arguments["label"])
        if arguments.get("aliases") is not None:
            body["aliases"] = list(arguments["aliases"])
        if arguments.get("description") is not None:
            body["description"] = str(arguments["description"])

        if needs_props_merge:
            current_node = _api("GET", f"/api/nodes/{encoded_id}")
            if _is_error(current_node):
                return [TextContent(type="text", text=current_node)]
            if not isinstance(current_node, dict):
                return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {current_node}")]

            merged_props = dict(current_node.get("properties") or {})
            if "domain" in arguments and arguments["domain"] is not None:
                dom_val = str(arguments["domain"]).strip()
                if dom_val:
                    merged_props["domain"] = dom_val
                else:
                    merged_props.pop("domain", None)

            existing_checklist = merged_props.get("checklist")
            current_list = list(existing_checklist) if isinstance(existing_checklist, list) else []

            if isinstance(arguments.get("checklist"), list):
                current_list = _normalize_checklist(arguments["checklist"])

            if isinstance(arguments.get("append_checklist"), list):
                current_list = _normalize_checklist(current_list + list(arguments["append_checklist"]))

            if isinstance(arguments.get("update_checklist_item"), dict):
                upd = arguments["update_checklist_item"]
                target_key = str(upd.get("target") or "").strip()
                matched = False
                for item in current_list:
                    if not isinstance(item, dict):
                        continue
                    if item.get("id") == target_key or item.get("text") == target_key:
                        if upd.get("status") in ("Untested", "Passed", "Failed", "Blocked"):
                            item["status"] = upd["status"]
                        if upd.get("text") is not None and str(upd["text"]).strip():
                            item["text"] = str(upd["text"]).strip()
                        matched = True
                        break
                if not matched:
                    return [TextContent(type="text", text=f"Error: 체크리스트에서 '{target_key}' 항목을 찾을 수 없습니다.")]

            if any(k in arguments and arguments[k] is not None for k in ("checklist", "append_checklist", "update_checklist_item")):
                merged_props["checklist"] = current_list

            body["properties"] = merged_props

        if not body:
            return [TextContent(type="text", text="Error: 수정할 필드가 지정되지 않았습니다.")]

        result = _api("PUT", f"/api/nodes/{encoded_id}", body)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        return [TextContent(type="text", text=f"노드 수정 완료: {node_id}")]

    elif name == "update_edge":
        edge_id = str(arguments["edge_id"])
        encoded_id = urllib.parse.quote(edge_id, safe="")
        body = {}
        if arguments.get("type") is not None:
            body["type"] = str(arguments["type"])
        if "action" in arguments and arguments["action"] is not None:
            body["action"] = str(arguments["action"])
        if arguments.get("test_status") is not None:
            body["test_status"] = str(arguments["test_status"])
        if not body:
            return [TextContent(type="text", text="Error: 수정할 엣지 필드가 지정되지 않았습니다.")]

        result = _api("PUT", f"/api/edges/{encoded_id}", body)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        new_id = result.get("new_id", edge_id) if isinstance(result, dict) else edge_id
        id_note = f" (새 ID: {new_id})" if new_id != edge_id else ""
        return [TextContent(type="text", text=f"엣지 수정 완료: {edge_id}{id_note}")]

    elif name == "clone_node":
        node_id = str(arguments["node_id"])
        encoded_id = urllib.parse.quote(node_id, safe="")
        payload = {"tag": str(arguments["tag"])} if arguments.get("tag") is not None else {}
        result = _api("POST", f"/api/nodes/{encoded_id}/clone", payload)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        if not isinstance(result, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {result}")]
        cloned_cnt = len(result.get("cloned_node_ids") or [])
        edge_cnt = len(result.get("cloned_edge_ids") or [])
        return [TextContent(
            type="text",
            text=f"노드 복제 완료: '{result.get('name')}' (루트 ID: {result.get('cloned_root_id')}, 노드 {cloned_cnt}개, 엣지 {edge_cnt}개)"
        )]

    elif name == "list_presets":
        data = _api("GET", "/api/presets")
        if _is_error(data):
            return [TextContent(type="text", text=data)]
        if not isinstance(data, list):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {data}")]
        lines = [f"📂 사용 가능한 프리셋 ({len(data)}개)\n"]
        for p in data:
            if not isinstance(p, dict):
                continue
            lock_tag = " [기본 보호]" if p.get("is_protected") else ""
            lines.append(f"• {p.get('name')} (id: {p.get('id')}){lock_tag} — 노드 {p.get('node_count', 0)}개 / 엣지 {p.get('edge_count', 0)}개")
            if p.get("description"):
                lines.append(f"    {p.get('description')}")
        return [TextContent(type="text", text="\n".join(lines))]

    elif name == "load_preset":
        preset_id = str(arguments["preset_id"])
        clean = bool(arguments.get("clean", False))
        encoded_id = urllib.parse.quote(preset_id, safe="")
        clean_str = "true" if clean else "false"
        result = _api("POST", f"/api/presets/{encoded_id}/load?clean={clean_str}")
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        if not isinstance(result, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {result}")]
        backup_note = f" (자동 백업: {result.get('backup_preset_id')})" if result.get("backup_preset_id") else ""
        return [TextContent(
            type="text",
            text=f"프리셋 로드 완료: '{preset_id}' (노드 {result.get('nodes_created', 0)}개, 엣지 {result.get('edges_created', 0)}개){backup_note}"
        )]

    elif name == "save_preset":
        body = {
            "id": str(arguments["preset_id"]),
            "name": str(arguments["name"]),
            "description": str(arguments.get("description") or ""),
        }
        result = _api("POST", "/api/presets", body)
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        if not isinstance(result, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {result}")]
        return [TextContent(
            type="text",
            text=f"프리셋 저장 완료: '{result.get('name')}' (id: {result.get('preset_id')}, 노드 {result.get('node_count', 0)}개, 엣지 {result.get('edge_count', 0)}개)"
        )]

    elif name == "migrate_legacy_data":
        dry_run = bool(arguments.get("dry_run", False))
        result = _api("POST", "/api/graph/migrate-legacy", {"dry_run": dry_run})
        if _is_error(result):
            return [TextContent(type="text", text=result)]
        if not isinstance(result, dict):
            return [TextContent(type="text", text=f"Error: 백엔드 응답 형식이 올바르지 않습니다: {result}")]

        total = result.get("total_changes", 0)
        mode_label = "미리보기(Dry-Run)" if dry_run else "레거시 데이터 호환 변환 완료"
        if total == 0:
            return [TextContent(type="text", text=f"✅ {mode_label}: 현재 그래프가 이미 최신 규격과 100% 호환됩니다 (변환 대상 0건).")]

        backup_note = f"\n• 사전 자동 백업: {result.get('backup_preset_id')}" if result.get("backup_preset_id") else ""
        lines = [
            f"🔄 {mode_label} (총 {total}건){backup_note}",
            f"• 구버전 노드 라벨 변환: {result.get('labels_migrated', 0)}건",
            f"• 구버전/대문자 엣지 타입 변환: {result.get('edges_migrated', 0)}건",
            f"• 레거시 체크리스트 포맷 정규화: {result.get('checklists_migrated', 0)}건",
            f"• 기타 속성 정규화: {result.get('props_normalized', 0)}건",
            f"• 동일 스코프 중복 이름 분리: {result.get('duplicate_names_resolved', 0)}건",
        ]
        for d in (result.get("details") or [])[:15]:
            lines.append(f"  - {d}")
        return [TextContent(type="text", text="\n".join(lines))]
    
    return [TextContent(type="text", text=f"Unknown tool: {name}")]


# ─── Entry Point ──────────────────────────────────────────────

async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
