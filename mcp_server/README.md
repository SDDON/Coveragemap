# CoverageMap MCP Server

CoverageMap 백엔드 API를 MCP 프로토콜로 래핑한 서버입니다.
AI 에이전트가 자연어로 테스트 커버리지 그래프를 일괄 구축·조회·갱신할 수 있습니다.

## 전제 조건

MCP 서버를 사용하려면 **Neo4j**와 **백엔드 서버(기본 포트 `8190`)**가 실행 중이어야 합니다:

```bash
# 1. Neo4j 실행 (Windows 로컬 바이너리 자동 탐색 또는 Docker)
run_db.bat
# 또는: docker compose up -d neo4j

# 2. 백엔드 실행
cd backend && uv run uvicorn main:app --port 8190 --reload
```

## 제공 도구 (Tools — 총 25종)

### 1. 그래프 조회 및 도메인 검색
| 도구 | 설명 | 예시 |
|------|------|------|
| `list_nodes` | 그래프 조회 (`filter`, `domain`, `label`, `test_status` 필터 및 소속 부모·도메인·액션 표시 지원) | "전투 도메인 노드랑 연결 보여줘" |
| `find_node` | 이름/별칭·도메인(`domain`)·상태(`test_status`)·라벨(`label`)·전역 여부(`is_global`) 조건 검색 (소속 부모 표시 포함) | "상점 도메인에서 Failed인 Popup 노드만 찾아줘" |
| `get_node_details` | 특정 노드의 도메인, 전역 여부(`is_global`), 체크리스트(`checklist`), 부모-자식 및 진입/진출 엣지 상세 조회 | "보상 팝업 노드 상세 정보 보여줘" |

### 2. 대량 구축 및 노드·엣지 편집
> **공식 9종 노드 라벨**: `Feature`, `Screen`, `Popup`, `Component`, `Content`, `System`, `Data`, `TestCase`, `Node`  
> **공식 7종 엣지 타입**: `Transition`, `Contains`, `Displays`, `Depends_On`, `Triggers`, `Tests`, `Return`

| 도구 | 설명 | 예시 |
|------|------|------|
| `batch_create_subgraph` | **다수 노드·엣지 단 1회 일괄 생성/연결** (`default_domain`, 로컬 `ref`/이름 참조, 기존 허브/배지 재사용 지원) | "전투 도메인 스테이지 30개 만들고 메인 로비랑 연결해줘" |
| `create_node` | 단일 노드 생성 (`label`, `name`, 선택: `domain`, `aliases`, `test_status`, `is_global`, `description`, `checklist`) | "결제 확인 Popup 노드 만들고 체크리스트 2개 넣어줘" |
| `update_node` | 기존 노드 속성(`name`, `label`, `domain`, `aliases`, `description`) 및 체크리스트(전체 교체·추가·개별 항목 수정) 편집 (ID 또는 고유 이름 지원) | "결제 확인 팝업 체크리스트 1번 항목 Passed로 바꿔줘" |
| `clone_node` | 지정 노드(및 `Contains` 자식·내부 엣지·글로벌 배지 연결)를 새 해시태그로 복제 후 `Untested` 초기화 | "파티 편성 #일반던전 노드를 #정예던전으로 복제해줘" |
| `delete_node` | 노드 및 연결 엣지 삭제 (ID 또는 고유 노드 이름 지원) | "임시 테스트 노드 삭제해" |
| `create_edge` | 두 노드 연결 (`source`, `target`에 ID 또는 고유 노드 이름 지정 가능, `type`, `action`, `test_status`) | "메인 로비에서 상점 화면으로 '상점 탭 터치' 액션 연결해" |
| `create_path` | **순차 경로 한 번에 생성** (ID 또는 고유 노드 이름 배열 + 구간별 `actions` 배열 지원) | "메인 로비 → 상점 화면 → 결제 팝업 경로 만들어줘" |
| `update_edge` | 기존 엣지의 `type`, `action`, `test_status` 수정 | "이 복귀 연결을 Return 타입으로 변경해줘" |
| `delete_edge` | 엣지 삭제 (`edge_id`) | "이 엣지 삭제해" |

### 3. 테스트 상태 마킹 및 스펙 변경(Ripple) 관리
| 도구 | 설명 | 예시 |
|------|------|------|
| `mark_status` | 단일 노드(ID 또는 고유 이름) / 엣지 상태 변경 (`Untested`/`Passed`/`Failed`/`Blocked`, 수동 고정 지원) | "로그인 화면을 Passed로 마킹해" |
| `batch_mark_status` | **다수 노드·엣지 상태 단 1회 일괄 변경** (`target_ids + status` 일괄 모드 또는 `updates` 개별 모드) | "전투 스테이지 1~10번 전부 Passed로 일괄 마킹해줘" |
| `mark_node_modified` | 특정 노드에 스펙 변경(`is_modified=true`, `note`) 표시 및 하류 영향권 하이라이트 활성화 | "상점 팝업 UI 개편됐다고 변경 표시해줘" |
| `acknowledge_node` | 스펙 변경 노드의 재검증 완료 확인(`is_modified=false`) 처리 | "상점 팝업 변경사항 확인 완료 처리해줘" |

### 4. QA 분석·감사·추천 코파일럿
| 도구 | 설명 | 예시 |
|------|------|------|
| `get_coverage` | 전체(도메인별 진행률 포함) 또는 특정 `domain`의 노드·엣지 커버리지 통계 조회 | "전투 도메인 테스트 진행률 알려줘" |
| `ask_test_status` | 특정 화면/기능의 검증 현황, 도메인, 수동 고정 사유 및 `Blocked` 근본 원인(`Failed` 원흉) 브리핑 | "패키지 상점 왜 차단됐어?" |
| `get_impact_scope` | 특정 노드 수정 시 하류 재검증 영향권(`Return` 제외) 산출 | "가챠 연출 바뀌면 어디 다시 테스트해야 해?" |
| `audit_cross_cutting` | 다국어(`Localization`), 사운드 등 전역 관심사 기준 누락 화면 감사 (`scope_root_id`, `domain` 범위 지정 지원) | "전투 도메인 화면들 다국어 배지 누락 감사해줘" |
| `get_next_test_targets` | 선행 조건이 모두 `Passed`되어 즉시 테스트 가능한 `Untested` 타겟 추천 (`domain` 필터 지원) | "상점 도메인에서 지금 바로 테스트 가능한 항목 알려줘" |

### 5. 프리셋(워크스페이스) 관리
| 도구 | 설명 | 예시 |
|------|------|------|
| `list_presets` | 저장된 프리셋(샘플 데이터셋, 사용자 워크스페이스, 자동 백업) 목록 조회 | "저장된 프리셋 목록 보여줘" |
| `load_preset` | 프리셋 불러오기 (`clean=true` 시 기존 그래프 자동 백업 후 교체) | "모바일 게임 QA 가이드 프리셋 새로 불러와줘" |
| `save_preset` | 현재 그래프 상태를 새 프리셋 JSON으로 저장 | "현재 그래프를 sprint_12_qa 프리셋으로 저장해줘" |
| `migrate_legacy_data` | 기존 저장 데이터의 구버전 라벨(`Modal`/`API` 등), 대문자 관계 타입(`CONTAINS`/`HAS` 등), 레거시 체크리스트 및 동일 스코프 중복 이름을 사전 자동 백업 후 현행 규격으로 호환 변환 (`dry_run` 미리보기 지원) | "기존 그래프 데이터 최신 규격으로 호환 변환해줘" |

## 사용 예시

### 예시 1: 도메인 서브그래프 한 번에 구축 (`batch_create_subgraph`)
10개 이상의 노드와 연결을 생성할 때는 개별 `create_node`/`create_edge`를 반복 호출하는 대신 `batch_create_subgraph` 1회 호출로 처리합니다:
```
"전투 도메인으로 스테이지 1~5번 화면을 만들고, 기존 '메인 로비'에서 각각 진입 연결한 뒤 1번→5번 간 Depends_On 의존성도 묶어줘"
```
→ AI가 `batch_create_subgraph(default_domain="전투", nodes=[...], edges=[...])` **단 1회 호출**로 기존 `'메인 로비'` 재사용 + 신규 노드 생성 + 엣지 연결을 즉시 완료합니다.

### 예시 2: 이름 기반 경로 생성 (`create_path`)
```
"메인 로비 → 상점 화면 → 결제 확인 팝업 경로를 각각 '상점 탭 터치', '패키지 구매 클릭' 액션으로 연결해줘"
```
→ `find_node` 사전 조회 없이 `create_path(node_ids=["메인 로비", "상점 화면", "결제 확인 팝업"], actions=["상점 탭 터치", "패키지 구매 클릭"])`로 바로 연결됩니다.

## 설정

`mcp_config.json` 등록 예시:
```json
{
  "coveragemap": {
    "command": "uv",
    "args": ["run", "python", "server.py"],
    "cwd": "<path-to-coveragemap>/mcp_server"
  }
}
```
