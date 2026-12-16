import { useEffect, useMemo, useRef } from 'react';
import type { Dispatch, SetStateAction, MutableRefObject } from 'react';
import { CoverageNode, CoverageEdge, CoverageEdgeData, ActiveImpactItem, ImpactFilterOperator } from '../types';
import {
  computeAffectedScope,
  computeRootCauseScope,
  computeScopedAuditScope,
  computeContentFocusScope,
  computeDomainScope,
  matchesNodeSearchQuery,
  getEdgesKey,
} from '../utils/graphScopes';
import { t } from '../locales/koKR';

export interface UseFocusContextProps {
  nodes: CoverageNode[];
  edges: CoverageEdge[];
  setNodes: Dispatch<SetStateAction<CoverageNode[]>>;
  setEdges: Dispatch<SetStateAction<CoverageEdge[]>>;
  selectedNode: CoverageNode | null;
  selectedEdge: CoverageEdge | null;
  hoveredNode: string | null;
  hoveredEdge: string | null;
  maxDepth: number;
  searchQuery: string;
  pinnedFocusNodeId: string | null;
  tracedRootNodeId: string | null;
  scopedAuditRootId: string | null;
  activeImpacts: ActiveImpactItem[];
  impactFilterOperator: ImpactFilterOperator;
  hasImpactOverlay: boolean;
  selectedDomain?: string | null;
  isDomainIsolated?: boolean;
  isDomainCompact?: boolean;
  graphVersion: number;
  isDraggingRef: MutableRefObject<boolean>;
}

export function useFocusContext({
  nodes,
  edges,
  setNodes,
  setEdges,
  selectedNode,
  selectedEdge,
  hoveredNode,
  hoveredEdge,
  maxDepth,
  searchQuery,
  pinnedFocusNodeId,
  tracedRootNodeId,
  scopedAuditRootId,
  activeImpacts,
  impactFilterOperator,
  hasImpactOverlay,
  selectedDomain = null,
  isDomainIsolated = false,
  isDomainCompact = false,
  graphVersion,
  isDraggingRef,
}: UseFocusContextProps) {
  const latestNodesRef = useRef<CoverageNode[]>(nodes);
  const latestEdgesRef = useRef<CoverageEdge[]>(edges);
  latestNodesRef.current = nodes;
  latestEdgesRef.current = edges;

  // 드래그 위치(position)나 className만 바뀔 때는 하이라이트 스코프 재계산 및 setNodes 연쇄 폭포수가 돌지 않도록 의미적 입력 키만 추출합니다.
  const nodesFocusKey = useMemo(
    () =>
      nodes
        .map(n => {
          const mod = n.data?.properties?.is_modified ?? n.data?.is_modified ? 1 : 0;
          const dom = String(n.data?.properties?.domain ?? n.data?.domain ?? '');
          const aliasKey = Array.isArray(n.data?.aliases) ? n.data.aliases.join(',') : '';
          const badgeKey = Array.isArray(n.data?.badges) ? n.data.badges.map(b => b.id).join(',') : '';
          return `${n.id}:${n.parentId || ''}:${n.hidden ? 1 : 0}:${n.data?.isCollapsed ? 1 : 0}:${n.data?.test_status || ''}:${mod}:${dom}:${n.data?.name || ''}:${aliasKey}:${badgeKey}`;
        })
        .join('|'),
    [nodes]
  );

  // 엣지 추가/삭제/타입/액션/속성 변경 키 — 엣지 연결 및 편집 즉시 Focus+Context 하이라이트 재계산 트리거
  const edgesKey = useMemo(() => getEdgesKey(edges), [edges]);

  /* eslint-disable react-hooks/exhaustive-deps -- nodesFocusKey 및 edgesKey로 의미적 변경만 정밀 추적하여 좌표/클래스 변경 시 불필요한 재계산 방지 */
  const affectedScope = useMemo(
    () => computeAffectedScope(latestNodesRef.current, latestEdgesRef.current, selectedNode?.id),
    [nodesFocusKey, edgesKey, selectedNode?.id]
  );
  const rootCauseScope = useMemo(
    () => computeRootCauseScope(tracedRootNodeId, latestNodesRef.current, latestEdgesRef.current),
    [tracedRootNodeId, nodesFocusKey, edgesKey]
  );
  const scopedAuditScope = useMemo(
    () => computeScopedAuditScope(scopedAuditRootId, latestNodesRef.current, latestEdgesRef.current),
    [scopedAuditRootId, nodesFocusKey, edgesKey]
  );
  const domainScope = useMemo(
    () => computeDomainScope(selectedDomain, latestNodesRef.current, latestEdgesRef.current),
    [selectedDomain, nodesFocusKey, edgesKey]
  );
  /* eslint-enable react-hooks/exhaustive-deps */

  // React Flow ResizeObserver가 가시 노드의 초기 측정(measured)을 완료했는지 확인 (미측정 상태에서 setNodes로 노드 참조 교체 시 handleBounds가 초기화되는 경합 방지)
  const allNodesMeasured = useMemo(
    () => nodes.length > 0 && nodes.every(n => n.hidden || Boolean(n.measured?.width && n.measured?.height)),
    [nodes]
  );

  const selectedNodeId = selectedNode?.id || null;
  const selectedNodeParentId = selectedNode?.parentId || null;
  const isSelectedGlobal = selectedNode?.data?.properties?.is_global === 'true';
  const selectedEdgeId = selectedEdge?.id || null;
  const selectedEdgeSource = selectedEdge?.source || null;
  const selectedEdgeTarget = selectedEdge?.target || null;

  useEffect(() => {
    if (isDraggingRef.current) return;
    const curNodes = latestNodesRef.current;
    const rawEdges = latestEdgesRef.current;
    if (curNodes.length === 0) return;

    // 도메인 격리(isDomainIsolated) 또는 컴팩트 뷰(isDomainCompact) 상태에서는
    // 화면에서 숨겨진 외부 허브/타 도메인 간선을 타고 BFS 하이라이트가 전파되어 숨긴 노드를 깨우지 않도록 탐색 간선을 제한합니다.
    const curEdges =
      selectedDomain && isDomainIsolated
        ? rawEdges.filter(e => domainScope.domainInternalEdgeIds.has(e.id))
        : selectedDomain && isDomainCompact
          ? rawEdges.filter(e => domainScope.domainEdgeIds.has(e.id))
          : rawEdges;

    const activeNodes = new Set<string>();
    const relatedNodes = new Set<string>();
    const incoming = new Set<string>();
    const outgoing = new Set<string>();
    const edgeHighlights = new Set<string>();
    const relatedEdges = new Set<string>();

    // 단일 O(N + E) 사전 인덱싱으로 루프 내 선형 filter/find를 모두 제거합니다.
    const nodeById = new Map<string, CoverageNode>();
    const nodeCollapseMap = new Map<string, { parentId?: string; isCollapsed?: boolean }>();
    const childrenByParentId = new Map<string, CoverageNode[]>();
    const containsEdgesByPair = new Map<string, string[]>();

    for (const n of curNodes) {
      nodeById.set(n.id, n);
      nodeCollapseMap.set(n.id, { parentId: n.parentId, isCollapsed: Boolean(n.data?.isCollapsed) });
      if (n.parentId) {
        let arr = childrenByParentId.get(n.parentId);
        if (!arr) {
          arr = [];
          childrenByParentId.set(n.parentId, arr);
        }
        arr.push(n);
      }
    }

    for (const ce of curEdges) {
      const et = String(ce.data?.type || ce.label || '').toLowerCase();
      if (et === 'contains' || et === 'has') {
        const pairKey = `${ce.source}->${ce.target}`;
        let list = containsEdgesByPair.get(pairKey);
        if (!list) {
          list = [];
          containsEdgesByPair.set(pairKey, list);
        }
        list.push(ce.id);
      }
    }

    const highlightContains = (parentId: string, childId: string) => {
      const ids = containsEdgesByPair.get(`${parentId}->${childId}`);
      if (ids) {
        for (const id of ids) edgeHighlights.add(id);
      }
    };

    const getProxyEdgeInfo = (e: CoverageEdge) => {
      const sInfo = nodeCollapseMap.get(e.source);
      const tInfo = nodeCollapseMap.get(e.target);
      const sParent = sInfo?.parentId ? nodeCollapseMap.get(sInfo.parentId) : undefined;
      const tParent = tInfo?.parentId ? nodeCollapseMap.get(tInfo.parentId) : undefined;
      const newSource = sParent?.isCollapsed ? (sInfo?.parentId as string) : e.source;
      const newTarget = tParent?.isCollapsed ? (tInfo?.parentId as string) : e.target;
      const domainType = String(e.data?.type || e.label || 'Transition');
      const isRerouted = newSource !== e.source || newTarget !== e.target;
      const proxyId = isRerouted ? `${newSource}-${newTarget}-${domainType}` : e.id;
      return { newSource, newTarget, proxyId };
    };

    const trimmedQuery = searchQuery.trim();
    const searchSeeds = trimmedQuery
      ? curNodes.filter(n => matchesNodeSearchQuery(n, trimmedQuery, nodeById))
      : [];
    const searchSeedIds = new Set(searchSeeds.map(s => s.id));

    const searchMatchedEdges = trimmedQuery
      ? curEdges.filter(e => {
          const q = trimmedQuery.toLowerCase();
          const qClean = q.replace(/^#+/, '').trim();
          const rawType = String(e.data?.type || '');
          const rawLabel = String(e.label || '');
          const typeLower = rawType.toLowerCase();
          const labelLower = rawLabel.toLowerCase();
          const localizedType = (t.edgeType[(rawType || rawLabel) as keyof typeof t.edgeType] || '').toLowerCase();
          const actionStr = String(e.data?.action || (typeof e.data?.properties?.action === 'string' ? e.data.properties.action : '') || '').toLowerCase();
          const statusStr = String(e.data?.test_status || '').toLowerCase();
          const propsObj = e.data?.properties || {};
          const propsMatched = Object.entries(propsObj).some(([k, v]) => {
            if (v === null || v === undefined) return false;
            const valStr = typeof v === 'object' ? JSON.stringify(v) : String(v);
            return (
              k.toLowerCase().includes(q) ||
              valStr.toLowerCase().includes(q) ||
              (qClean.length > 0 && (k.toLowerCase().includes(qClean) || valStr.toLowerCase().includes(qClean)))
            );
          });
          return (
            typeLower.includes(q) ||
            labelLower.includes(q) ||
            localizedType.includes(q) ||
            actionStr.includes(q) ||
            statusStr.includes(q) ||
            (qClean.length > 0 &&
              (typeLower.includes(qClean) || labelLower.includes(qClean) || localizedType.includes(qClean) || actionStr.includes(qClean) || statusStr.includes(qClean))) ||
            propsMatched
          );
        })
      : [];
    const searchMatchedEdgeIds = new Set(searchMatchedEdges.map(e => e.id));
    const hasSearchMatch = searchSeeds.length > 0 || searchMatchedEdges.length > 0;
    const hasPinnedFocus = Boolean(pinnedFocusNodeId && nodeById.has(pinnedFocusNodeId));

    const addGlobalHolders = (globalId: string) => {
      for (const n of curNodes) {
        const badges = n.data?.badges || [];
        if (badges.some(b => b.id === globalId)) {
          activeNodes.add(n.id);
          if (n.parentId) {
            activeNodes.add(n.parentId);
            highlightContains(n.parentId, n.id);
          }
        }
      }
    };

    if (scopedAuditScope.nodeIds.size > 0) {
      scopedAuditScope.nodeIds.forEach(id => {
        activeNodes.add(id);
        if (id !== scopedAuditRootId) outgoing.add(id);
      });
      scopedAuditScope.edgeIds.forEach(eid => edgeHighlights.add(eid));
    } else if (hasPinnedFocus || hasSearchMatch) {
      const baseSeeds: string[] = [];
      if (hasPinnedFocus && pinnedFocusNodeId) baseSeeds.push(pinnedFocusNodeId);
      for (const s of searchSeeds) {
        if (!baseSeeds.includes(s.id)) baseSeeds.push(s.id);
        if (String(s.data?.properties?.is_global ?? s.data?.is_global ?? '').toLowerCase() === 'true') {
          addGlobalHolders(s.id);
        }
      }
      if (baseSeeds.length > 0) {
        const scope = computeContentFocusScope(baseSeeds, curNodes, curEdges, maxDepth);
        scope.activeNodes.forEach(id => activeNodes.add(id));
        scope.incoming.forEach(id => incoming.add(id));
        scope.outgoing.forEach(id => outgoing.add(id));
        scope.edgeHighlights.forEach(eid => edgeHighlights.add(eid));
      }

      if (searchMatchedEdges.length > 0) {
        searchMatchedEdges.forEach(me => {
          edgeHighlights.add(me.id);
          activeNodes.add(me.source);
          activeNodes.add(me.target);
          const pInfo = getProxyEdgeInfo(me);
          activeNodes.add(pInfo.newSource);
          activeNodes.add(pInfo.newTarget);
          const sParentId = nodeCollapseMap.get(me.source)?.parentId;
          const tParentId = nodeCollapseMap.get(me.target)?.parentId;
          if (sParentId) {
            activeNodes.add(sParentId);
            highlightContains(sParentId, me.source);
          }
          if (tParentId) {
            activeNodes.add(tParentId);
            highlightContains(tParentId, me.target);
          }
        });
      }

      // 상태 마킹 시 포커스 유지 규칙:
      // pinnedFocusNodeId 또는 searchQuery 활성 상태에서는 주변 노드/엣지를 클릭해 selectedNode/selectedEdge가 바뀌어도
      // BFS 시드를 덮어쓰지 않고 유지하며, 현재 클릭해 편집 중인 대상도 선명하게 표시합니다.
      if (selectedNodeId) {
        if (isSelectedGlobal) addGlobalHolders(selectedNodeId);
        else {
          activeNodes.add(selectedNodeId);
          if (selectedNodeParentId) activeNodes.add(selectedNodeParentId);
          for (const e of curEdges) {
            if ((e.source === selectedNodeId && activeNodes.has(e.target)) || (e.target === selectedNodeId && activeNodes.has(e.source))) {
              edgeHighlights.add(e.id);
            }
          }
        }
      }
      if (selectedEdgeId && selectedEdgeSource && selectedEdgeTarget) {
        edgeHighlights.add(selectedEdgeId);
        activeNodes.add(selectedEdgeSource);
        activeNodes.add(selectedEdgeTarget);
        for (const e of curEdges) {
          const pInfo = getProxyEdgeInfo(e);
          if (pInfo.proxyId === selectedEdgeId) {
            edgeHighlights.add(e.id);
            activeNodes.add(pInfo.newSource);
            activeNodes.add(pInfo.newTarget);
          }
        }
      }
    } else if (selectedNodeId) {
      if (isSelectedGlobal) addGlobalHolders(selectedNodeId);
      else {
        const scope = computeContentFocusScope([selectedNodeId], curNodes, curEdges, maxDepth);
        scope.activeNodes.forEach(id => activeNodes.add(id));
        scope.incoming.forEach(id => incoming.add(id));
        scope.outgoing.forEach(id => outgoing.add(id));
        scope.edgeHighlights.forEach(eid => edgeHighlights.add(eid));
      }
    } else if (selectedEdgeId && selectedEdgeSource && selectedEdgeTarget) {
      edgeHighlights.add(selectedEdgeId);
      activeNodes.add(selectedEdgeSource);
      activeNodes.add(selectedEdgeTarget);
      for (const e of curEdges) {
        const pInfo = getProxyEdgeInfo(e);
        if (pInfo.proxyId === selectedEdgeId) {
          edgeHighlights.add(e.id);
          activeNodes.add(pInfo.newSource);
          activeNodes.add(pInfo.newTarget);
        }
        // Highlight sibling edges that point to the same target node to show the "Test Group"
        if (e.target === selectedEdgeTarget && e.id !== selectedEdgeId) {
          relatedEdges.add(e.id);
          relatedNodes.add(e.source);
        }
      }
    }

    // Add hovered elements to active set (호버 시 또는 드래그 연결 직후 커서가 타겟 노드에 머물 때 연결 엣지 및 1-홉 이웃 노드가 즉시 활성 표시되도록 포함)
    if (hoveredNode && !selectedNodeId) {
      if (!selectedEdgeId && !hasPinnedFocus && !hasSearchMatch && !scopedAuditRootId) {
        const hScope = computeContentFocusScope([hoveredNode], curNodes, curEdges, 1);
        hScope.activeNodes.forEach(id => activeNodes.add(id));
        hScope.incoming.forEach(id => incoming.add(id));
        hScope.outgoing.forEach(id => outgoing.add(id));
        hScope.edgeHighlights.forEach(eid => edgeHighlights.add(eid));
      } else {
        activeNodes.add(hoveredNode);
      }
    }
    if (hoveredEdge) {
      for (const e of curEdges) {
        const pInfo = getProxyEdgeInfo(e);
        if (e.id === hoveredEdge || pInfo.proxyId === hoveredEdge) {
          edgeHighlights.add(e.id);
          activeNodes.add(pInfo.newSource);
          activeNodes.add(pInfo.newTarget);
        }
      }
    }

    const hasAnyFocus = Boolean(
      selectedNodeId || selectedEdgeId || hasSearchMatch || hasPinnedFocus || hoveredNode || hoveredEdge || scopedAuditRootId
    );

    const impactMatchedNodeSet = new Set<string>();
    if (hasImpactOverlay) {
      for (const n of curNodes) {
        const childNodes = n.data?.hasChildren ? (childrenByParentId.get(n.id) || []) : [];
        const matching = activeImpacts.filter(item =>
          item.globalNodeId === n.id ||
          item.connectedIds.has(n.id) ||
          Boolean(n.data?.isCollapsed && childNodes.some(c => item.connectedIds.has(c.id)))
        );
        const isMatched = impactFilterOperator === 'AND' ? matching.length === activeImpacts.length : matching.length >= 1;
        if (isMatched) impactMatchedNodeSet.add(n.id);
      }
    }

    setNodes(nds => {
      if (nds.some(n => !n.hidden && (!n.measured?.width || !n.measured?.height))) return nds;
      let changed = false;
      const next = nds.map(n => {
        let cls = (n.className || '').replace(/\b(de-emphasized|active|related|highlight-[a-z-]+|impact-[a-z0-9-]+|domain-[a-z0-9-]+|status-[a-z-]+)\b/g, '').trim();
        const st = (n.data?.test_status || 'untested').toLowerCase();
        cls += ' status-' + st;
        const isRootCauseNode = rootCauseScope.nodeIds.has(n.id);

        // COLLAPSED_SCREEN_IMPACT_HIGHLIGHT_SPEC 4.1:
        // 접힌 부모 Screen(isCollapsed)의 하위 자식 컴포넌트가 글로벌 영향도(activeImpacts) 또는 스펙 변경 영향권(affectedScope)에 포함된 경우 상향 롤업
        const childNodes = n.data?.hasChildren ? (childrenByParentId.get(n.id) || []) : [];
        const matchingImpacts = hasImpactOverlay
          ? activeImpacts.filter(item =>
              item.globalNodeId === n.id ||
              item.connectedIds.has(n.id) ||
              Boolean(n.data?.isCollapsed && childNodes.some(c => item.connectedIds.has(c.id)))
            )
          : [];
        const isNodeMatched = hasImpactOverlay && (impactFilterOperator === 'AND' ? matchingImpacts.length === activeImpacts.length : matchingImpacts.length >= 1);

        const nextSlots: Record<string, number> = {};
        if (hasImpactOverlay) {
          activeImpacts.forEach(item => {
            if (item.connectedIds.has(n.id)) nextSlots[item.globalNodeId] = item.slotIndex;
          });
        }
        const impactedChildrenInOverlay = hasImpactOverlay
          ? childNodes.filter(c => impactFilterOperator === 'AND' ? activeImpacts.every(item => item.connectedIds.has(c.id)) : activeImpacts.some(item => item.connectedIds.has(c.id)))
          : [];
        const impactedChildrenInRipple = childNodes.filter(c => c.data?.properties?.is_modified === true || c.data?.properties?.is_modified === 'true' || affectedScope.nodeIds.has(c.id));
        const impactedChildCount = n.data?.isCollapsed ? (hasImpactOverlay ? impactedChildrenInOverlay.length : impactedChildrenInRipple.length) : 0;

        // Impact mode classes
        if (hasImpactOverlay) {
          if (isNodeMatched) {
            cls += ` impact-highlighted impact-slot-${matchingImpacts[0].slotIndex}`;
            if (matchingImpacts.length >= 2) cls += ' impact-multi-overlap';
            if (activeImpacts.some(item => item.globalNodeId === n.id)) cls += ' impact-source';
          } else if (!n.data?.isCollapsed && impactedChildrenInOverlay.length > 0) {
            // GLOBAL_IMPACT_ISOLATION_AND_NAVIGATION_SPEC 4.1:
            // 펼쳐진 부모 컨테이너 내부에 영향받는 자식이 있는 경우 격리 모드에서도 컨테이너 외곽선을 은은하게 유지
            cls += ' impact-parent-container';
          }
          if (selectedNodeId === n.id || hoveredNode === n.id) cls += ' active';
          if (selectedNodeId === n.id) cls += ' highlight-selected';
        } else if (activeNodes.has(n.id) || hoveredNode === n.id || isRootCauseNode) {
          cls += ' active';
          if (selectedNodeId === n.id) cls += ' highlight-selected';
          if (searchSeedIds.has(n.id)) cls += ' highlight-search-match';
          if (outgoing.has(n.id)) cls += ' highlight-outgoing';
          if (incoming.has(n.id)) cls += ' highlight-incoming';
        } else if (relatedNodes.has(n.id)) {
          cls += ' related';
        } else if (hasAnyFocus) {
          cls += ' de-emphasized';
        }

        // 논리 도메인 필터링 클래스 (PROPOSAL_TAG_BASED_DOMAIN_GROUPING 4.1)
        if (selectedDomain) {
          if (domainScope.matchedNodeIds.has(n.id)) cls += ' domain-matched';
          else if (domainScope.hubNodeIds.has(n.id)) cls += ' domain-hub';
        }

        // 결함 원인 역추적(Root Cause Tracing, Spec 3.3) — 선행 결함 경로 맥동 강조
        if (isRootCauseNode) cls += ' highlight-root-cause';
        // D. 변경 영향권(Impact Ripple) — Focus 상태와 독립적으로 유지되는 순수 CSS 클래스
        const isNodeAffected = affectedScope.nodeIds.has(n.id);
        if (isNodeAffected) cls += ' highlight-affected';

        const prevSlots: Record<string, number> = n.data?.activeImpactSlots || {};
        const slotsChanged = Object.keys(prevSlots).length !== Object.keys(nextSlots).length || Object.keys(nextSlots).some(k => prevSlots[k] !== nextSlots[k]);
        const dataChanged =
          (n.data?.impactedChildCount || 0) !== impactedChildCount ||
          Boolean(n.data?.isAffected) !== isNodeAffected ||
          slotsChanged;
        const nextCls = cls.trim();

        if (n.className !== nextCls || dataChanged) {
          changed = true;
          // className만 변경되고 내부 data가 동일한 경우에는 n.data 참조를 그대로 보존하여 CoverageNode memo가 깨지지 않게 유지합니다!
          return {
            ...n,
            className: nextCls,
            data: dataChanged
              ? { ...n.data, impactedChildCount, isAffected: isNodeAffected, activeImpactSlots: nextSlots }
              : n.data,
          };
        }
        return n;
      });
      return changed ? next : nds;
    });

    setEdges(eds => {
      let changed = false;
      const next = eds.map(e => {
        let cls = (e.className || '').replace(/\b(de-emphasized|active|related|highlight-[a-z-]+|impact-[a-z0-9-]+|domain-[a-z0-9-]+|status-[a-z-]+|edge-contains)\b/g, '').trim();
        const etLower = String(e.data?.type || e.label || '').toLowerCase();
        const isContains = etLower === 'contains' || etLower === 'has';
        if (isContains) cls += ' edge-contains';
        cls += ' status-' + (e.data?.test_status || 'untested').toLowerCase();
        const isRootCauseEdge = rootCauseScope.edgeIds.has(e.id);
        const isDirectImpactEdge = hasImpactOverlay && (impactFilterOperator === 'AND' ? activeImpacts.every(item => item.edgeIds.has(e.id)) : activeImpacts.some(item => item.edgeIds.has(e.id)));
        const isInterMatchedEdge = hasImpactOverlay && !isContains && impactMatchedNodeSet.has(e.source) && impactMatchedNodeSet.has(e.target);
        const isImpactEdge = isDirectImpactEdge || isInterMatchedEdge;

        // Impact mode edge classes
        if (isImpactEdge) cls += ' impact-edge';
        else if (!hasImpactOverlay && (edgeHighlights.has(e.id) || hoveredEdge === e.id || isRootCauseEdge)) {
          cls += ' active highlight-edge';
          if (searchMatchedEdgeIds.has(e.id)) cls += ' highlight-search-match';
        }
        else if (!hasImpactOverlay && relatedEdges.has(e.id)) cls += ' related';
        else if (!hasImpactOverlay && hasAnyFocus) cls += ' de-emphasized';

        // 논리 도메인 필터링 간선 클래스 (PROPOSAL_TAG_BASED_DOMAIN_GROUPING 4.1)
        if (selectedDomain && domainScope.domainEdgeIds.has(e.id)) {
          cls += ' domain-edge';
        }
        if (selectedDomain && domainScope.domainInternalEdgeIds.has(e.id)) {
          cls += ' domain-internal-edge';
        }

        // 결함 원인 역추적 엣지 강조
        if (isRootCauseEdge) cls += ' highlight-root-cause';
        // D. 수정 노드에서 뻗어나가는 영향권 엣지
        if (affectedScope.edgeIds.has(e.id)) cls += ' highlight-affected';

        const nextCls = cls.trim();
        if (e.className !== nextCls) {
          changed = true;
          const nextData: CoverageEdgeData | undefined = e.data;
          return { ...e, className: nextCls, data: nextData };
        }
        return e;
      });
      return changed ? next : eds;
    });
  }, [
    selectedNodeId,
    selectedNodeParentId,
    isSelectedGlobal,
    selectedEdgeId,
    selectedEdgeSource,
    selectedEdgeTarget,
    hoveredNode,
    hoveredEdge,
    maxDepth,
    searchQuery,
    pinnedFocusNodeId,
    activeImpacts,
    impactFilterOperator,
    hasImpactOverlay,
    selectedDomain,
    isDomainIsolated,
    isDomainCompact,
    domainScope,
    affectedScope,
    rootCauseScope,
    scopedAuditScope,
    scopedAuditRootId,
    nodesFocusKey,
    edgesKey,
    allNodesMeasured,
    graphVersion,
    setNodes,
    setEdges,
    isDraggingRef,
  ]);

  return {
    affectedScope,
    rootCauseScope,
    scopedAuditScope,
    domainScope,
  };
}
