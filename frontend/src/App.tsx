// Living TC 4-Stage 연쇄 전파 엔진 (백엔드 compute_synthesized_status 와 동일 규칙)
import { useState, useRef, useCallback, useEffect, useMemo } from 'react';
import {
  ReactFlow,
  Panel,
  Controls,
  Background,
  ConnectionMode,
  Connection,
  NodeChange,
  EdgeChange,
  ReactFlowInstance,
  useNodesState,
  useEdgesState,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Tooltip } from 'react-tooltip';
import {
  CoverageNode,
  CoverageEdge,
  ApiNode,
  EditFormData,
  RightPanelTab,
  HealthStatus,
} from './types';
import CustomCoverageNode from './CoverageNode';
import FloatingEdge from './FloatingEdge';
import { PresetManagerModal } from './components/PresetManagerModal';
import { InspectorPanel } from './components/Inspector';
import {
  TopToolbar,
  DomainFilterBar,
  WorkspaceSelectorOverlay,
  CanvasContextMenu,
  QuickConnectPopover,
  PendingConnectBanner,
  PinnedFocusBanner,
  ImpactStatsBar,
  SystemStatusPill,
  HelpModal,
  ErrorToast,
  EmptyStateOverlay,
  LoadingOverlay,
} from './components/CanvasOverlays';
import { calculateEdgeBundling } from './utils/edgeBundling';
import { computeDomainScope, getSmartDefaultEdgeType } from './utils/graphScopes';
import { FILTERABLE_NODE_TYPES } from './utils/constants';
import { api, getLastLocalMutationAt } from './api/client';
import { useUndoStack } from './hooks/useUndoStack';
import { useImpactOverlay } from './hooks/useImpactOverlay';
import { useGraphSync } from './hooks/useGraphSync';
import { useGraphLayout } from './hooks/useGraphLayout';
import { useFocusContext } from './hooks/useFocusContext';
import { useGraphOperations } from './hooks/useGraphOperations';
import { useCanvasBadgeEvents } from './hooks/useCanvasBadgeEvents';
import { useQuickConnect } from './hooks/useQuickConnect';

const nodeTypes = { custom: CustomCoverageNode };
const edgeTypes = { floating: FloatingEdge };

export default function App() {
  const [nodes, setNodes, onNodesChange] = useNodesState<CoverageNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<CoverageEdge>([]);
  const [rfInstance, setRfInstance] = useState<ReactFlowInstance<CoverageNode, CoverageEdge> | null>(null);

  const [selectedNode, setSelectedNode] = useState<CoverageNode | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<CoverageEdge | null>(null);
  const [hoveredNode, setHoveredNode] = useState<string | null>(null);
  const [hoveredEdge, setHoveredEdge] = useState<string | null>(null);

  const [rightPanelTab, setRightPanelTab] = useState<RightPanelTab>('view');
  const [filterText, setFilterText] = useState<string>(() => localStorage.getItem('savedWorkspace') || '');
  const [showAllDomains, setShowAllDomains] = useState<boolean>(() => localStorage.getItem('savedShowAll') === 'true');
  const [maxDepth, setMaxDepth] = useState<number>(1);
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [visibleTypes, setVisibleTypes] = useState<Set<string>>(() => new Set(FILTERABLE_NODE_TYPES));
  const [hideUnconnectedEdges, setHideUnconnectedEdges] = useState<boolean>(false);
  const [selectedDomain, setSelectedDomain] = useState<string | null>(null);
  const [isDomainIsolated, setIsDomainIsolated] = useState<boolean>(false);
  const [aliases, setAliases] = useState<string[]>([]);
  const [globalNodesList, setGlobalNodesList] = useState<ApiNode[]>([]);

  const [isCreatingNode, setIsCreatingNode] = useState<boolean>(false);
  const [editFormData, setEditFormData] = useState<EditFormData>({
    id: '',
    label: 'Node',
    name: '',
    aliases: [],
    description: '',

    test_status: 'Untested',
    type: 'node',
  });
  const [errorToast, setErrorToast] = useState<string | null>(null);
  const [healthStatus, setHealthStatus] = useState<HealthStatus>('checking');
  const [showHelp, setShowHelp] = useState<boolean>(false);
  const [showPresetManager, setShowPresetManager] = useState<boolean>(false);
  const isDraggingRef = useRef<boolean>(false);

  const [contextMenu, setContextMenu] = useState<{ x: number; y: number; show: boolean } | null>(null);
  // B. Mark Blocked(📌 수동 차단) 사유 입력 UI 상태 — null이면 입력창 닫힘
  const [blockReasonDraft, setBlockReasonDraft] = useState<string | null>(null);
  // 결함 원인 역추적(Trace Root Cause) 활성 대상 노드 ID (AI_IMPLEMENTATION_SPEC 3.3)
  const [tracedRootNodeId, setTracedRootNodeId] = useState<string | null>(null);
  // 특정 콘텐츠 중심 확인을 위한 포커스 고정 노드 ID (Content Focus Pinning)
  const [pinnedFocusNodeId, setPinnedFocusNodeId] = useState<string | null>(null);
  // 그래프 전체 재조회(/api/graph) 완료 횟수 — 재조회로 className이 초기화되면 하이라이트 effect를 다시 적용하기 위함
  const [graphVersion, setGraphVersion] = useState<number>(0);

  const nodesRef = useRef<CoverageNode[]>(nodes);
  const edgesRef = useRef<CoverageEdge[]>(edges);
  const selectedNodeRef = useRef<CoverageNode | null>(selectedNode);
  const selectedEdgeRef = useRef<CoverageEdge | null>(selectedEdge);
  const editFormDataRef = useRef<EditFormData>(editFormData);
  const isCreatingNodeRef = useRef<boolean>(isCreatingNode);
  const createSessionRef = useRef<number>(0);
  const pendingCreatePosRef = useRef<{ x: number; y: number } | null>(null);
  nodesRef.current = nodes;
  edgesRef.current = edges;
  selectedNodeRef.current = selectedNode;
  selectedEdgeRef.current = selectedEdge;
  editFormDataRef.current = editFormData;
  isCreatingNodeRef.current = isCreatingNode;

  const triggerRefresh = useCallback(() => setGraphVersion(v => v + 1), []);

  const fetchAliases = useCallback(async () => {
    try {
      const res = await fetch('/api/aliases', { cache: 'no-store' });
      if (res.ok) {
        const data = (await res.json()) as string[];
        setAliases(data);
      }
    } catch {
      setAliases([]);
    }
  }, []);

  const fetchGlobals = useCallback(async () => {
    try {
      const data = await api.globals.fetchGlobals();
      setGlobalNodesList(data);
    } catch {
      setGlobalNodesList([]);
    }
  }, []);

  const nodesAliasesKey = useMemo(
    () => nodes.map(n => `${n.id}:${(n.data?.aliases || []).join(',')}`).join('|'),
    [nodes]
  );

  const { loading, error: layoutError, setError: setLayoutError, unparentNodesOnContainsDelete, relayoutFocused, nodesStructuralKey, nodesStatusKey } = useGraphLayout({
    nodes, edges, triggerRefresh, filterText, maxDepth, visibleTypes, graphVersion, rfInstance, setNodes, setEdges, nodesRef,
    selectedNodeRef, setSelectedNode, setEditFormData, isCreatingNodeRef,
  });

  const { persist, syncStatusesFromServer, applyLocalStatusChanges, executeMutation } = useGraphSync({
    setNodes, setEdges, setSelectedNode, setSelectedEdge, setEditFormData, setErrorToast,
    nodesRef, edgesRef, selectedNodeRef, selectedEdgeRef, editFormDataRef,
  });

  const { pushUndo } = useUndoStack({
    nodesRef, setNodes, setEdges, setSelectedNode, setSelectedEdge, setEditFormData, setErrorToast,
    syncStatusesFromServer, unparentNodesOnContainsDelete, selectedEdge, edgesRef, selectedNodeRef,
    setPinnedFocusNodeId, triggerRefresh,
  });

  const {
    activeImpacts, setActiveImpacts, impactFilterOperator, setImpactFilterOperator,
    isImpactIsolated, toggleImpactIsolation, focusNodeFromImpactList, hasImpactOverlay,
    toggleImpact, removeImpact, deactivateImpact, modifiedNoteDraft, setModifiedNoteDraft, handleMarkModified, handleAcknowledge,
  } = useImpactOverlay({
    nodesRef, setNodes, setEdges, setSelectedNode, setSelectedEdge, setEditFormData, setIsCreatingNode, setSearchQuery, setPinnedFocusNodeId, setErrorToast, rfInstance,
    pushNodeUndoSnapshot: node => pushUndo({
      type: 'UPDATE_NODE', id: node.id,
      previousData: { label: node.data?.label || 'Node', name: node.data?.name || '', aliases: node.data?.aliases || [], test_status: node.data?.test_status || 'Untested', properties: { ...(node.data?.properties || {}) } },
    }),
  });

  const { hoveredGlobalBadgeId } = useCanvasBadgeEvents({
    nodesRef, setNodes, setEdges, selectedNode, setSelectedNode, setSelectedEdge, persist, executeMutation,
    pushUndo, setEditFormData, setRightPanelTab, setIsCreatingNode,
  });

  const { rootCauseScope } = useFocusContext({
    nodes, edges, setNodes, setEdges, selectedNode, selectedEdge, hoveredNode, hoveredEdge, maxDepth, searchQuery,
    pinnedFocusNodeId, tracedRootNodeId, scopedAuditRootId: null, activeImpacts, impactFilterOperator, hasImpactOverlay, selectedDomain, graphVersion, isDraggingRef,
  });

  const {
    createEdgeBetweenNodes, handleQuickCreateAndConnect, onNodesDelete, onEdgesDelete, handleDetachFromParent,
    handleDelete, handleSaveStatus, handleUpdateEdgeStatusById, handleReverseEdge, saveChecklist, handleCloneNode, handleSave,
  } = useGraphOperations({
    nodesRef, edgesRef, selectedNodeRef, selectedEdgeRef, editFormData, setNodes, setEdges, setSelectedNode, setSelectedEdge,
    setPinnedFocusNodeId, setActiveImpacts, pushUndo, applyLocalStatusChanges, syncStatusesFromServer, triggerRefresh, unparentNodesOnContainsDelete, setErrorToast,
    isCreatingNode, setIsCreatingNode, isCreatingNodeRef, createSessionRef, rfInstance, setEditFormData, filterText, setFilterText, showAllDomains, setShowAllDomains,
    selectedDomain, setSelectedDomain, setIsDomainIsolated, pendingCreatePosRef, setAliases, fetchAliases, fetchGlobals,
  });

  const {
    isConnecting, connectDragRef, quickConnectOpenedAtRef, quickConnectPopover, setQuickConnectPopover, pendingConnectSource, setPendingConnectSource,
    onConnectStart, onConnectEnd, onNodeClick,
  } = useQuickConnect({ nodesRef, createEdgeBetweenNodes });

  /**
   * 상단 툴바 'Add Node' 버튼 및 캔버스 빈 공간 우클릭 '➕ 새 노드 추가' 공통 핸들러:
   * 이전에 엣지(type: 'edge')나 노드가 선택되어 있었더라도 선택 상태를 해제하고
   * editFormData를 새 노드 생성 초기값(type: 'node')으로 리셋하여 EditNodeForm이 즉시 표시되도록 보장합니다.
   */
  const startCreateNode = useCallback((screenPos?: { x: number; y: number }) => {
    createSessionRef.current += 1;
    isCreatingNodeRef.current = true;
    pendingCreatePosRef.current = screenPos || null;
    if (nodesRef.current.some(n => n.selected)) {
      const nextNds = nodesRef.current.map(n => (n.selected ? { ...n, selected: false } : n));
      nodesRef.current = nextNds;
      setNodes(nextNds);
    }
    if (edgesRef.current.some(e => e.selected)) {
      const nextEds = edgesRef.current.map(e => (e.selected ? { ...e, selected: false } : e));
      edgesRef.current = nextEds;
      setEdges(nextEds);
    }
    selectedNodeRef.current = null;
    selectedEdgeRef.current = null;
    setSelectedNode(null);
    setSelectedEdge(null);
    setErrorToast(null);
    setBlockReasonDraft(null);
    setModifiedNoteDraft('');
    setTracedRootNodeId(null);
    setEditFormData({
      id: '',
      label: 'Node',
      name: '',
      aliases: filterText ? [filterText] : [],
      description: '',
  
      test_status: 'Untested',
      properties: selectedDomain && selectedDomain !== '__unassigned__' ? { domain: selectedDomain } : {},
      type: 'node',
    });
    setIsCreatingNode(true);
    setRightPanelTab('edit');
  }, [filterText, selectedDomain, setNodes, setEdges, setModifiedNoteDraft]);

  // 고정된 포커스 노드가 그래프 재로드/필터 변경으로 사라지면 고정 해제
  useEffect(() => {
    if (pinnedFocusNodeId && !nodes.some(n => n.id === pinnedFocusNodeId)) {
      setPinnedFocusNodeId(null);
    }
  }, [pinnedFocusNodeId, nodes]);

  const prevSelectionIdRef = useRef<string | null>(null);
  useEffect(() => {
    const currentId = selectedNode?.id || selectedEdge?.id || (isCreatingNode ? '__new__' : null);
    if (currentId !== prevSelectionIdRef.current) {
      if (currentId) {
        setRightPanelTab('edit');
      } else {
        setRightPanelTab(prev => (prev === 'edit' ? 'view' : prev));
      }
      prevSelectionIdRef.current = currentId;
    }
  }, [selectedNode?.id, selectedEdge?.id, isCreatingNode]);

  const handleQuickFind = useCallback(() => {
    setRightPanelTab('view');
    setTimeout(() => {
      const searchEl = document.getElementById('searchHighlight') as HTMLInputElement | null;
      if (searchEl) {
        searchEl.focus();
        searchEl.select();
      }
    }, 30);
  }, []);

  const handleFocusNodeFromSearch = useCallback((nodeId: string, openEditTab = false) => {
    if (!openEditTab) {
      prevSelectionIdRef.current = nodeId;
    }
    focusNodeFromImpactList(nodeId);
    if (openEditTab) {
      setRightPanelTab('edit');
    } else {
      setRightPanelTab('view');
    }
  }, [focusNodeFromImpactList]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'f') {
        if (showPresetManager || showHelp) return;
        e.preventDefault();
        handleQuickFind();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [handleQuickFind, showPresetManager, showHelp]);

  // 부모 노드들이 접힌(isCollapsed) 개괄 뷰 상태에서의 대리 간선(Proxy Edge) 정책 (항목 A):
  // - 동일 그룹 내부 간선(newSource === newTarget)은 숨김 처리하여 내부 복잡도 제거
  // - 외부 그룹과의 연결 간선은 부모 컨테이너로 위임(Reroute)하되, 기존 '...' 축약 대신
  //   원래 관계 타입(Transition, Depends_On 등)과 병합 건수(예: Transition (×2))를 명시하고
  //   최악 상태(Failed > Blocked > Passed > Untested) 및 활성 하이라이트 클래스를 롤업 보존합니다.
  const visibleEdges = useMemo(() => {
    const edgeMap = new Map<string, CoverageEdge>();
    const reroutedCountMap = new Map<string, number>();

    const statusRank = (st?: string): number => {
      const s = String(st || '').toLowerCase();
      if (s.includes('failed')) return 4;
      if (s.includes('blocked')) return 3;
      if (s.includes('passed')) return 2;
      return 1;
    };

    const mergeEdgeClasses = (clsA: string, clsB: string): string => {
      const tokensA = clsA.split(/\s+/).filter(Boolean);
      const tokensB = clsB.split(/\s+/).filter(Boolean);
      const union = new Set<string>([...tokensA, ...tokensB]);
      // 하나라도 de-emphasized가 아니면(활성 간선이 섞여 있으면) de-emphasized 해제
      if (!tokensA.includes('de-emphasized') || !tokensB.includes('de-emphasized')) {
        union.delete('de-emphasized');
      }
      // 상태 클래스는 가장 심각한 상태(Failed > Blocked > Passed > Untested) 하나만 유지
      const allStatuses = Array.from(union).filter(tk => tk.startsWith('status-'));
      allStatuses.forEach(tk => union.delete(tk));
      const bestStatus = allStatuses.sort((a, b) => statusRank(b) - statusRank(a))[0] || 'status-untested';
      union.add(bestStatus);
      return Array.from(union).join(' ');
    };

    // Ensure memoization invalidates on structural or status updates
    if (!nodesStructuralKey && !nodesStatusKey && !edges) return [];

    const nodeInfoMap = new Map<string, { parentId?: string; isCollapsed?: boolean }>();
    for (const n of nodesRef.current) {
      nodeInfoMap.set(n.id, { parentId: n.parentId, isCollapsed: Boolean(n.data?.isCollapsed) });
    }

    edges.forEach(e => {
      const sInfo = nodeInfoMap.get(e.source);
      const tInfo = nodeInfoMap.get(e.target);
      const sParentInfo = sInfo?.parentId ? nodeInfoMap.get(sInfo.parentId) : undefined;
      const tParentInfo = tInfo?.parentId ? nodeInfoMap.get(tInfo.parentId) : undefined;
      const sCollapsed = sParentInfo?.isCollapsed;
      const tCollapsed = tParentInfo?.isCollapsed;
      const newSource = sCollapsed ? (sInfo?.parentId as string) : e.source;
      const newTarget = tCollapsed ? (tInfo?.parentId as string) : e.target;
      if (newSource === newTarget) return;

      const isRerouted = newSource !== e.source || newTarget !== e.target;
      const domainType = String(e.data?.type || e.label || 'Transition');
      const key = `${newSource}-${newTarget}-${domainType}`;
      const finalEdge: CoverageEdge = { ...e, source: newSource, target: newTarget };
      if (isRerouted) {
        const nextCount = (reroutedCountMap.get(key) || 0) + 1;
        reroutedCountMap.set(key, nextCount);
        finalEdge.id = key;
        finalEdge.selected = !isCreatingNode && Boolean(e.selected || selectedEdge?.id === key);
        finalEdge.label = nextCount > 1 ? `${domainType} (×${nextCount})` : domainType;
        finalEdge.type = 'floating';
        const existing = edgeMap.get(key);
        if (!existing) {
          finalEdge.data = {
            ...(e.data || { test_status: 'Untested' }),
            type: domainType,
            underlyingEdgeIds: [e.id],
          };
          edgeMap.set(key, finalEdge);
        } else {
          const mergedCls = mergeEdgeClasses(existing.className || '', finalEdge.className || '');
          const worstStatus =
            statusRank(finalEdge.data?.test_status) > statusRank(existing.data?.test_status)
              ? finalEdge.data?.test_status
              : existing.data?.test_status;
          const prevUnderlying = existing.data?.underlyingEdgeIds || [existing.id];
          const nextUnderlying = prevUnderlying.includes(e.id) ? prevUnderlying : [...prevUnderlying, e.id];
          edgeMap.set(key, {
            ...existing,
            selected: !isCreatingNode && Boolean(existing.selected || e.selected || selectedEdge?.id === key),
            label: `${domainType} (×${nextCount})`,
            className: mergedCls,
            data: {
              ...(existing.data || {}),
              type: domainType,
              action: existing.data?.action || finalEdge.data?.action,
              test_status: worstStatus || 'Untested',
              underlyingEdgeIds: nextUnderlying,
            },
          });
        }
      } else {
        finalEdge.selected = !isCreatingNode && Boolean(e.selected || selectedEdge?.id === e.id);
        edgeMap.set(e.id, finalEdge);
      }
    });
    return calculateEdgeBundling(Array.from(edgeMap.values()));
  }, [edges, nodesStructuralKey, nodesStatusKey, selectedEdge?.id, isCreatingNode]);

  const visibleEdgesRef = useRef<CoverageEdge[]>(visibleEdges);
  visibleEdgesRef.current = visibleEdges;

  const handleNodesChange = useCallback((changes: NodeChange<CoverageNode>[]) => {
    if (isCreatingNodeRef.current && changes.some(c => c.type === 'select' && c.selected)) {
      isCreatingNodeRef.current = false;
      setIsCreatingNode(false);
    }
    onNodesChange(changes);
  }, [onNodesChange]);

  const handleEdgesChange = useCallback((changes: EdgeChange<CoverageEdge>[]) => {
    if (isCreatingNodeRef.current && changes.some(c => c.type === 'select' && c.selected)) {
      isCreatingNodeRef.current = false;
      setIsCreatingNode(false);
    }
    const mappedChanges: EdgeChange<CoverageEdge>[] = [];
    for (const c of changes) {
      if (c.type === 'select') {
        const vEdge = visibleEdges.find(ve => ve.id === c.id);
        const uIds = vEdge?.data?.underlyingEdgeIds;
        if (Array.isArray(uIds) && uIds.length > 0) {
          for (const uid of uIds) {
            mappedChanges.push({ ...c, id: uid });
          }
          continue;
        }
      }
      mappedChanges.push(c);
    }
    onEdgesChange(mappedChanges);
  }, [onEdgesChange, visibleEdges]);

  const onConnect = useCallback(async (conn: Connection) => {
    if (!conn.source || !conn.target || conn.source === conn.target) return;
    connectDragRef.current.didConnect = true;
    await createEdgeBetweenNodes(conn.source, conn.target);
  }, [connectDragRef, createEdgeBetweenNodes]);

  const onSelectionChange = useCallback(({ nodes: selNodes, edges: selEdges }: { nodes: CoverageNode[]; edges: CoverageEdge[] }) => {
    if (isCreatingNodeRef.current) return;
    const nextNode = selNodes.length > 0 ? selNodes[0] : null;
    let nextEdge: CoverageEdge | null = selEdges.length > 0 ? selEdges[0] : null;
    if (selEdges.length > 1) {
      const selIdSet = new Set(selEdges.map(se => se.id));
      const matchedProxy = visibleEdgesRef.current.find(ve => {
        const uIds = ve.data?.underlyingEdgeIds;
        return Array.isArray(uIds) && uIds.length > 1 && uIds.every(uid => selIdSet.has(uid));
      });
      if (matchedProxy) {
        nextEdge = matchedProxy;
      }
    } else if (nextEdge) {
      const uIds = nextEdge.data?.underlyingEdgeIds;
      if (Array.isArray(uIds) && uIds.length === 1) {
        nextEdge = edgesRef.current.find(re => re.id === uIds[0]) || nextEdge;
      }
    }

    if (
      !nextNode &&
      !nextEdge &&
      (selectedNodeRef.current?.data?.is_global === true ||
        String(selectedNodeRef.current?.data?.properties?.is_global ?? '').toLowerCase() === 'true')
    ) {
      return;
    }

    setSelectedNode(prev => {
      if (prev?.id !== nextNode?.id) {
        // 선택 대상(id)이 바뀌면 이전 노드용 입력(차단 사유/변경 메모/원인 역추적/노드 복제 박스)은 닫고 비웁니다.
        // (React Flow는 노드 data가 바뀌어도 selection을 새 객체로 다시 알려주므로 id 기준으로만 초기화)
        setBlockReasonDraft(null);
        setModifiedNoteDraft('');
        setTracedRootNodeId(null);
      }
      return nextNode;
    });
    setSelectedEdge(nextEdge);

    if (nextNode) {
      setEditFormData({
        id: nextNode.id, label: nextNode.data?.label || 'Node', name: nextNode.data?.name || '', aliases: nextNode.data?.aliases || [],
        description: nextNode.data?.description || '', test_status: nextNode.data?.test_status || 'Untested',
        properties: { ...(nextNode.data?.properties || {}) }, type: 'node',
      });
      setIsCreatingNode(false);
    } else if (nextEdge) {
      setEditFormData({
        id: nextEdge.id, source: nextEdge.source, target: nextEdge.target,
        label: (nextEdge.label as string) || nextEdge.data?.type || 'Transition', name: '', aliases: [], description: '',
        test_status: nextEdge.data?.test_status || 'Untested', edgeType: nextEdge.data?.type || (nextEdge.label as string) || 'Transition',
        action: nextEdge.data?.action || '', properties: { ...(nextEdge.data?.properties || {}) }, type: 'edge',
      });
      setIsCreatingNode(false);
    }
  }, [setEditFormData, setModifiedNoteDraft]);

  useEffect(() => {
    let mounted = true;
    const fetchAliases = async () => {
      try {
        const res = await fetch('/api/aliases', { cache: 'no-store' });
        if (res.ok && mounted) {
          const data = (await res.json()) as string[];
          setAliases(data);
        }
      } catch {
        if (mounted) setAliases([]);
      }
    };
    fetchAliases();
    fetchGlobals();
    return () => { mounted = false; };
  }, [graphVersion, nodesAliasesKey, fetchGlobals]);

  const lastSeenRevisionRef = useRef<number | null>(null);
  const showPresetManagerRef = useRef<boolean>(showPresetManager);
  showPresetManagerRef.current = showPresetManager;

  useEffect(() => {
    let mounted = true;
    const pollHealthAndRevision = async () => {
      try {
        const info = await api.system.fetchHealthInfo();
        if (!mounted) return;
        setHealthStatus(info.ok ? 'ok' : 'error');
        if (typeof info.graphRevision === 'number') {
          if (lastSeenRevisionRef.current === null) {
            lastSeenRevisionRef.current = info.graphRevision;
          } else if (info.graphRevision > lastSeenRevisionRef.current) {
            lastSeenRevisionRef.current = info.graphRevision;
            const recentlyMutatedLocally = Date.now() - getLastLocalMutationAt() < 4500;
            const isBusyUI =
              isDraggingRef.current ||
              isCreatingNodeRef.current ||
              showPresetManagerRef.current;
            if (!recentlyMutatedLocally && !isBusyUI) {
              triggerRefresh();
            }
          }
        }
      } catch {
        if (mounted) setHealthStatus('error');
      }
    };
    void pollHealthAndRevision();
    const interval = setInterval(pollHealthAndRevision, 5000);
    const onWindowFocus = () => { void pollHealthAndRevision(); };
    window.addEventListener('focus', onWindowFocus);
    return () => {
      mounted = false;
      clearInterval(interval);
      window.removeEventListener('focus', onWindowFocus);
    };
  }, [triggerRefresh]);

  const parentNodes = useMemo(() => nodes.filter(n => n.data?.hasChildren), [nodes]);
  const allParentsCollapsed = useMemo(
    () => parentNodes.length > 0 && parentNodes.every(n => n.data?.isCollapsed),
    [parentNodes]
  );

  // 도메인 칩 선택 및 격리 모드 전환 시 상단 HUD / 우측 Inspector 패널 가림 영역을 제외하고
  // 대상 도메인 노드들의 절대 좌표 바운딩 박스를 유효 캔버스 중앙에 정확히 배치합니다.
  const focusDomainCamera = useCallback((domain: string | null) => {
    setTimeout(() => {
      if (!rfInstance) return;
      try {
        const currentNodes = nodesRef.current;
        const nodeById = new Map<string, CoverageNode>();
        currentNodes.forEach(n => nodeById.set(n.id, n));

        const targetIds = new Set<string>();
        if (!domain) {
          currentNodes.forEach(n => {
            if (!n.hidden && !n.parentId) targetIds.add(n.id);
          });
          if (targetIds.size === 0) {
            currentNodes.forEach(n => {
              if (!n.hidden) targetIds.add(n.id);
            });
          }
        } else {
          const scope = computeDomainScope(domain, currentNodes, edgesRef.current);
          const candidateIds = scope.cameraNodeIds.size > 0 ? scope.cameraNodeIds : scope.matchedNodeIds;
          candidateIds.forEach(id => {
            const nd = nodeById.get(id);
            if (!nd) return;
            if (nd.hidden && nd.parentId) {
              const pNode = nodeById.get(nd.parentId);
              if (pNode && !pNode.hidden) targetIds.add(pNode.id);
            } else if (!nd.hidden) {
              targetIds.add(nd.id);
            }
          });
        }

        if (targetIds.size === 0) return;

        let minX = Infinity;
        let minY = Infinity;
        let maxX = -Infinity;
        let maxY = -Infinity;

        targetIds.forEach(id => {
          const nd = rfInstance.getNode(id) || nodeById.get(id);
          if (!nd) return;
          const internalNd = rfInstance.getInternalNode?.(id);
          let absX = nd.position.x;
          let absY = nd.position.y;
          if (
            internalNd?.internals?.positionAbsolute &&
            Number.isFinite(internalNd.internals.positionAbsolute.x) &&
            Number.isFinite(internalNd.internals.positionAbsolute.y)
          ) {
            absX = internalNd.internals.positionAbsolute.x;
            absY = internalNd.internals.positionAbsolute.y;
          } else {
            let currParentId = nd.parentId;
            const visited = new Set<string>();
            while (currParentId && !visited.has(currParentId)) {
              visited.add(currParentId);
              const pNode = rfInstance.getNode(currParentId) || nodeById.get(currParentId);
              if (!pNode) break;
              absX += pNode.position.x;
              absY += pNode.position.y;
              currParentId = pNode.parentId;
            }
          }
          const isExpandedGroup = Boolean(nd.data?.hasChildren && !nd.data?.isCollapsed);
          const w =
            nd.measured?.width ||
            Number(nd.width) ||
            Number(nd.style?.width) ||
            (isExpandedGroup ? 420 : 240);
          const h =
            nd.measured?.height ||
            Number(nd.height) ||
            Number(nd.style?.height) ||
            (isExpandedGroup ? 280 : 96);

          if (absX < minX) minX = absX;
          if (absY < minY) minY = absY;
          if (absX + w > maxX) maxX = absX + w;
          if (absY + h > maxY) maxY = absY + h;
        });

        if (!Number.isFinite(minX) || !Number.isFinite(minY)) return;

        const rfEl = document.querySelector('.react-flow') as HTMLElement | null;
        const rfRect = rfEl?.getBoundingClientRect();
        const totalW = rfRect?.width || window.innerWidth || 1280;
        const totalH = rfRect?.height || window.innerHeight || 720;

        const hudEl = document.querySelector('.top-hud-panel') as HTMLElement | null;
        const hudRect = hudEl?.getBoundingClientRect();
        const inspectorEl = document.querySelector('.details-panel') as HTMLElement | null;
        const inspectorRect = inspectorEl?.getBoundingClientRect();

        const topInset = hudRect ? Math.min(totalH * 0.35, Math.max(72, hudRect.bottom - (rfRect?.top || 0) + 20)) : 96;
        const rightInset =
          inspectorRect && inspectorRect.width > 0
            ? Math.min(totalW * 0.45, Math.max(0, (rfRect?.right || totalW) - inspectorRect.left + 20))
            : 360;
        const leftInset = 40;
        const bottomInset = 48;

        const usableW = Math.max(240, totalW - leftInset - rightInset);
        const usableH = Math.max(200, totalH - topInset - bottomInset);

        const boxW = Math.max(220, maxX - minX);
        const boxH = Math.max(120, maxY - minY);
        const padFactor = domain ? 0.82 : 0.86;
        const minZoom = domain ? 0.25 : 0.12;
        const maxZoom = domain ? 1.15 : 1.0;

        const rawZoom = Math.min((usableW * padFactor) / boxW, (usableH * padFactor) / boxH);
        const zoom = Math.max(minZoom, Math.min(maxZoom, rawZoom));

        const boxCenterX = (minX + maxX) / 2;
        const boxCenterY = (minY + maxY) / 2;
        const usableCenterX = leftInset + usableW / 2;
        const usableCenterY = topInset + usableH / 2;

        const x = usableCenterX - boxCenterX * zoom;
        const y = usableCenterY - boxCenterY * zoom;

        rfInstance.setViewport({ x, y, zoom }, { duration: 400 });
      } catch {
        // Ignore viewport errors
      }
    }, 60);
  }, [rfInstance]);

  // CROSS_CUTTING_LOCALIZATION_AUDIT_SPEC 3.1 & 4.1:
  // 배지 Hover 시 글로벌 노드를 화면 중앙에 강제 소환(hidden: false, position: center)하지 않고,
  // 현재 캔버스에 이미 표시 중인 연결 노드들에만 경량 외곽선 하이라이트(.hovered-global-neighbor)를 부여합니다.
  const renderedNodes = useMemo(() => {
    if (!hoveredGlobalBadgeId) return nodes;
    return nodes.map(n => {
      if (n.hidden) return n;
      const badges = n.data?.badges || [];
      if (badges.some(b => b.id === hoveredGlobalBadgeId)) {
        return { ...n, className: `${n.className || ''} hovered-global-neighbor` };
      }
      return n;
    });
  }, [nodes, hoveredGlobalBadgeId]);

  const renderedEdges = useMemo(() => {
    if (!hoveredGlobalBadgeId || !rfInstance) return visibleEdges;
    const globalOnCanvas = nodes.find(gn => gn.id === hoveredGlobalBadgeId && !gn.hidden);
    if (!globalOnCanvas) return visibleEdges;
    const tempEdges: CoverageEdge[] = [];
    nodes.forEach(n => {
      if (n.hidden) return;
      const badges = n.data?.badges || [];
      const badge = badges.find(b => b.id === hoveredGlobalBadgeId);
      if (badge) {
        tempEdges.push({
          id: `hover-edge-${n.id}-${badge.id}`,
          source: hoveredGlobalBadgeId,
          target: n.id,
          type: 'floating',
          animated: true,
          style: { stroke: '#00e5ff', strokeWidth: 2, strokeDasharray: '5,5' },
        });
      }
    });
    return [...visibleEdges, ...tempEdges];
  }, [nodes, visibleEdges, hoveredGlobalBadgeId, rfInstance]);

  const canvasClassName = [
    (selectedNode || selectedEdge || searchQuery.length > 0 || pinnedFocusNodeId || hoveredNode || hoveredEdge || hoveredGlobalBadgeId) ? 'has-selection' : '',
    hasImpactOverlay ? 'has-impact' : '',
    hasImpactOverlay && isImpactIsolated ? 'is-isolated' : '',
    selectedDomain ? 'domain-active' : '',
    selectedDomain && isDomainIsolated ? 'domain-isolated' : '',
    hideUnconnectedEdges ? 'hide-unconnected-edges' : '',
    isConnecting ? 'react-flow--connecting' : '',
  ].filter(Boolean).join(' ');

  return (
    <div style={{ width: '100vw', height: '100vh', position: 'relative' }}>
      <WorkspaceSelectorOverlay
        show={filterText === '' && !showAllDomains && aliases.length > 0}
        aliases={aliases}
        onSelectAlias={a => { setFilterText(a); setShowAllDomains(true); }}
        onLoadAll={() => setShowAllDomains(true)}
        onOpenPresets={() => setShowPresetManager(true)}
      />

      <ReactFlow<CoverageNode, CoverageEdge>
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        minZoom={0.05}
        onInit={setRfInstance}
        isValidConnection={conn => {
          if (!conn.source || !conn.target || conn.source === conn.target) return false;
          const srcNode = nodesRef.current.find(n => n.id === conn.source);
          const tgtNode = nodesRef.current.find(n => n.id === conn.target);
          if (srcNode?.parentId && srcNode.parentId === conn.target) return false;
          const srcGlobal = srcNode?.data?.is_global === true || String(srcNode?.data?.properties?.is_global ?? '').toLowerCase() === 'true';
          const tgtGlobal = tgtNode?.data?.is_global === true || String(tgtNode?.data?.properties?.is_global ?? '').toLowerCase() === 'true';
          if (srcGlobal && tgtGlobal) return false;
          if (getSmartDefaultEdgeType(srcNode, tgtNode) === 'Contains') {
            if (srcGlobal || tgtGlobal) return false;
            if (tgtNode?.parentId) return false;
            if (srcNode?.parentId || tgtNode?.data?.hasChildren) return false;
          }
          return true;
        }}
        nodes={renderedNodes}
        edges={renderedEdges}
        onNodesChange={handleNodesChange}
        onEdgesChange={handleEdgesChange}
        onSelectionChange={onSelectionChange}
        onNodesDelete={onNodesDelete}
        onEdgesDelete={onEdgesDelete}
        onNodeDragStart={() => { isDraggingRef.current = true; }}
        onNodeDragStop={(_, node) => {
          isDraggingRef.current = false;
          if (node && !node.parentId && Number.isFinite(node.position?.x) && Number.isFinite(node.position?.y)) {
            const nextX = Math.round(node.position.x * 100) / 100;
            const nextY = Math.round(node.position.y * 100) / 100;
            setNodes(nds => nds.map(n => (
              n.id === node.id
                ? { ...n, data: { ...n.data, properties: { ...(n.data?.properties || {}), layout_x: nextX, layout_y: nextY } } }
                : n
            )));
            void api.nodes.savePositions({ positions: [{ id: node.id, x: nextX, y: nextY }] }).catch(() => {});
          }
        }}
        onConnect={onConnect}
        onNodeClick={(e, node) => {
          createSessionRef.current += 1;
          isCreatingNodeRef.current = false;
          setIsCreatingNode(false);
          onNodeClick(e, node);
        }}
        onEdgeClick={(_, edge) => {
          if (nodesRef.current.some(n => n.selected)) {
            setNodes(nds => nds.map(n => (n.selected ? { ...n, selected: false } : n)));
          }
          const uIds = edge.data?.underlyingEdgeIds;
          const effectiveEdge =
            Array.isArray(uIds) && uIds.length === 1
              ? (edgesRef.current.find(re => re.id === uIds[0]) || edge)
              : edge;
          createSessionRef.current += 1;
          isCreatingNodeRef.current = false;
          setSelectedNode(null);
          setSelectedEdge(effectiveEdge);
          setEditFormData({
            id: effectiveEdge.id,
            source: effectiveEdge.source,
            target: effectiveEdge.target,
            label: (effectiveEdge.label as string) || effectiveEdge.data?.type || 'Transition',
            name: '',
            aliases: [],
            description: '',
        
            test_status: effectiveEdge.data?.test_status || 'Untested',
            edgeType: effectiveEdge.data?.type || (effectiveEdge.label as string) || 'Transition',
            action: effectiveEdge.data?.action || '',
            properties: { ...(effectiveEdge.data?.properties || {}) },
            type: 'edge',
          });
          setIsCreatingNode(false);
        }}
        onConnectStart={onConnectStart}
        onConnectEnd={onConnectEnd}
        onPaneClick={() => {
          if (Date.now() - quickConnectOpenedAtRef.current > 300) {
            setQuickConnectPopover(null);
          }
          createSessionRef.current += 1;
          isCreatingNodeRef.current = false;
          selectedNodeRef.current = null;
          selectedEdgeRef.current = null;
          setSelectedNode(null);
          setSelectedEdge(null);
          setIsCreatingNode(false);
          setEditFormData(prev => (prev.type === 'edge' ? { ...prev, id: '', type: 'node' } : prev));
          if (hasImpactOverlay) deactivateImpact();
          setContextMenu(null);
          window.dispatchEvent(new CustomEvent('selectBadgeNode', { detail: null }));
        }}
        onPaneContextMenu={e => { e.preventDefault(); setContextMenu({ x: e.clientX, y: e.clientY, show: true }); }}
        onNodeMouseEnter={(_, node) => setHoveredNode(node.id)}
        onNodeMouseLeave={() => setHoveredNode(null)}
        onEdgeMouseEnter={(_, edge) => setHoveredEdge(edge.id)}
        onEdgeMouseLeave={() => setHoveredEdge(null)}
        connectionMode={ConnectionMode.Loose}
        className={canvasClassName}
        deleteKeyCode={['Backspace', 'Delete']}
        fitView
      >
        <Controls />
        <Background />

        {/* 통합 상단 HUD 스택 (반화면 960×1080 및 HD 1920×1080 무결성 보장: 우측 인스펙터 패널 영역 침범 방지 및 2단 스택 배치) */}
        <Panel position="top-left" className="top-hud-panel">
          <div className="top-hud-stack">
            <TopToolbar
              filterText={filterText}
              showAllDomains={showAllDomains}
              onAddNode={() => startCreateNode()}
              onSwitchWorkspace={() => { fetchAliases(); setFilterText(''); setShowAllDomains(false); localStorage.removeItem('savedWorkspace'); localStorage.removeItem('savedShowAll'); }}
              onOpenPresets={() => setShowPresetManager(true)}
              onOpenHelp={() => setShowHelp(true)}
              onQuickFind={handleQuickFind}
              onRelayout={relayoutFocused}
              hasParentNodes={parentNodes.length > 0}
              allParentsCollapsed={allParentsCollapsed}
              onToggleCollapseAll={() => {
                window.dispatchEvent(
                  new CustomEvent('toggleCollapseAllNodes', { detail: { collapsed: !allParentsCollapsed } })
                );
              }}
            />

            <DomainFilterBar
              nodes={nodes}
              selectedDomain={selectedDomain}
              onSelectDomain={domain => {
                setSelectedDomain(domain);
                if (!domain) {
                  setIsDomainIsolated(false);
                }
                focusDomainCamera(domain);
              }}
              isDomainIsolated={isDomainIsolated}
              onToggleDomainIsolate={() => {
                setIsDomainIsolated(prev => !prev);
                if (selectedDomain) {
                  focusDomainCamera(selectedDomain);
                }
              }}
            />
          </div>
        </Panel>

        <InspectorPanel
          rightPanelTab={rightPanelTab} setRightPanelTab={setRightPanelTab}
          nodes={nodes} edges={edges} nodesRef={nodesRef} edgesRef={edgesRef}
          setNodes={setNodes} setEdges={setEdges}
          selectedNode={selectedNode} selectedEdge={selectedEdge}
          setSelectedNode={setSelectedNode} setSelectedEdge={setSelectedEdge}
          liveEditNode={nodes.find(n => n.id === selectedNode?.id) || selectedNode}
          isCreatingNode={isCreatingNode} setIsCreatingNode={setIsCreatingNode} editFormData={editFormData} setEditFormData={setEditFormData}
          filterText={filterText} setFilterText={setFilterText} aliases={aliases}
          searchQuery={searchQuery} setSearchQuery={setSearchQuery}
          visibleTypes={visibleTypes} setVisibleTypes={setVisibleTypes}
          maxDepth={maxDepth} setMaxDepth={setMaxDepth}
          hideUnconnectedEdges={hideUnconnectedEdges} setHideUnconnectedEdges={setHideUnconnectedEdges}
          rfInstance={rfInstance}
          globalNodesList={globalNodesList} activeImpacts={activeImpacts}
          toggleImpact={toggleImpact} fetchGlobals={fetchGlobals} triggerRefresh={triggerRefresh}
          tracedRootNodeId={tracedRootNodeId} setTracedRootNodeId={setTracedRootNodeId} rootCauseScope={rootCauseScope}
          pinnedFocusNodeId={pinnedFocusNodeId} setPinnedFocusNodeId={setPinnedFocusNodeId}
          pendingConnectSource={pendingConnectSource} setPendingConnectSource={setPendingConnectSource}
          blockReasonDraft={blockReasonDraft} setBlockReasonDraft={setBlockReasonDraft}
          modifiedNoteDraft={modifiedNoteDraft} setModifiedNoteDraft={setModifiedNoteDraft}
          handleSaveStatus={handleSaveStatus} handleUpdateEdgeStatusById={handleUpdateEdgeStatusById} handleReverseEdge={handleReverseEdge} handleMarkModified={handleMarkModified}
          handleAcknowledge={handleAcknowledge} handleCloneNode={handleCloneNode}
          handleDetachFromParent={handleDetachFromParent} saveChecklist={saveChecklist}
          handleDelete={handleDelete} handleSave={handleSave} setErrorToast={setErrorToast}
          onFocusNode={handleFocusNodeFromSearch}
        />

        <SystemStatusPill healthStatus={healthStatus} />
      </ReactFlow>

      <CanvasContextMenu
        contextMenu={contextMenu}
        onClose={() => setContextMenu(null)}
        onAddNode={pos => startCreateNode(pos)}
        onFitView={() => { if (rfInstance) rfInstance.fitView({ padding: 0.2, duration: 800 }); }}
        onRefresh={triggerRefresh}
      />
      <QuickConnectPopover
        popover={quickConnectPopover}
        nodes={nodes}
        edges={edges}
        onClose={() => setQuickConnectPopover(null)}
        onSelectEdgeType={et => setQuickConnectPopover(prev => (prev ? { ...prev, edgeType: et, edgeTypeManuallySet: true } : null))}
        onSearchChange={search => setQuickConnectPopover(prev => (prev ? { ...prev, search } : null))}
        onConnect={targetId => {
          if (!quickConnectPopover) return;
          const popoverSnap = quickConnectPopover;
          setQuickConnectPopover(null);
          createEdgeBetweenNodes(popoverSnap.sourceNodeId, targetId, popoverSnap.edgeTypeManuallySet ? popoverSnap.edgeType : undefined);
        }}
        onCreateAndConnect={(newNodeName, newNodeLabel) => {
          if (!quickConnectPopover) return;
          const popoverSnap = quickConnectPopover;
          setQuickConnectPopover(null);
          handleQuickCreateAndConnect(
            popoverSnap.sourceNodeId,
            newNodeName,
            newNodeLabel,
            popoverSnap.edgeType,
            { x: popoverSnap.x, y: popoverSnap.y }
          );
        }}
        onPickOnCanvas={() => {
          if (!quickConnectPopover) return;
          setPendingConnectSource({ nodeId: quickConnectPopover.sourceNodeId, edgeType: quickConnectPopover.edgeType, edgeTypeManuallySet: quickConnectPopover.edgeTypeManuallySet });
          setQuickConnectPopover(null);
        }}
      />
      <PendingConnectBanner
        source={pendingConnectSource}
        nodes={nodes}
        hasImpactOverlay={hasImpactOverlay}
        onCancel={() => setPendingConnectSource(null)}
      />
      <PinnedFocusBanner
        pinnedFocusNodeId={pinnedFocusNodeId}
        nodes={nodes}
        hasImpactOverlay={hasImpactOverlay}
        onUnpin={() => setPinnedFocusNodeId(null)}
      />
      {/* Preset Manager Modal */}
      <PresetManagerModal
        isOpen={showPresetManager}
        onClose={() => setShowPresetManager(false)}
        onPresetLoaded={() => {
          nodesRef.current = [];
          setFilterText('');
          setShowAllDomains(true);
          triggerRefresh();
          setTimeout(() => { if (rfInstance) rfInstance.fitView({ padding: 0.15, duration: 600 }); }, 300);
        }}
      />
      <ImpactStatsBar
        activeImpacts={activeImpacts}
        nodes={nodes}
        operator={impactFilterOperator}
        onChangeOperator={setImpactFilterOperator}
        onRemoveImpact={removeImpact}
        onDeactivate={deactivateImpact}
        isIsolated={isImpactIsolated}
        onToggleIsolation={toggleImpactIsolation}
        onSelectNodeFromList={focusNodeFromImpactList}
        selectedNodeId={selectedNode?.id}
      />
      <ErrorToast error={errorToast || layoutError} onClose={() => { setErrorToast(null); setLayoutError(null); }} />
      <EmptyStateOverlay show={nodes.length === 0 && !loading} />
      <LoadingOverlay loading={loading} />
      <HelpModal isOpen={showHelp} onClose={() => setShowHelp(false)} />
      <Tooltip id="app-tooltip" className="custom-tooltip" place="left" />
    </div>
  );
}
