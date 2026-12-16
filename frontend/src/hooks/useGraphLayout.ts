import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import type { Dispatch, SetStateAction, MutableRefObject } from 'react';
import type { ReactFlowInstance } from '@xyflow/react';
import type { CoverageNode, CoverageEdge, ApiNode, ApiEdge, CoverageNodeData } from '../types/graph';
import type { EditFormData } from '../types/ui';
import { getLayoutedElements, layoutSubflowChildren } from '../layout';
import { calculateEdgeBundling } from '../utils/edgeBundling';
import { FILTERABLE_NODE_TYPES } from '../utils/constants';
import { api } from '../api/client';

interface GlobalDetectable {
  properties?: { is_global?: string | boolean };
  is_global?: string | boolean;
}

const isNodeGlobal = (nodeOrProps: GlobalDetectable | null | undefined): boolean => {
  if (!nodeOrProps) return false;
  const val = nodeOrProps.properties?.is_global ?? nodeOrProps.is_global;
  return val === true || val === 'true' || String(val).toLowerCase() === 'true';
};

interface UseGraphLayoutProps {
  nodes: CoverageNode[];
  edges: CoverageEdge[];
  nodesRef: MutableRefObject<CoverageNode[]>;
  selectedNodeRef?: MutableRefObject<CoverageNode | null>;
  isCreatingNodeRef?: MutableRefObject<boolean>;
  setNodes: Dispatch<SetStateAction<CoverageNode[]>>;
  setEdges: Dispatch<SetStateAction<CoverageEdge[]>>;
  setSelectedNode?: Dispatch<SetStateAction<CoverageNode | null>>;
  setHoveredNode?: Dispatch<SetStateAction<string | null>>;
  setHoveredEdge?: Dispatch<SetStateAction<string | null>>;
  setEditFormData?: Dispatch<SetStateAction<EditFormData>>;
  filterText: string;
  maxDepth: number;
  visibleTypes?: Set<string>;
  visibleTypesRef?: MutableRefObject<Set<string>>;
  rfInstance: ReactFlowInstance<CoverageNode, CoverageEdge> | null;
  refreshKey?: number;
  graphVersion?: number;
  triggerRefresh: () => void;
  setGraphVersion?: Dispatch<SetStateAction<number>>;
}

export function useGraphLayout({
  nodes = [],
  edges = [],
  nodesRef,
  selectedNodeRef,
  isCreatingNodeRef,
  setNodes,
  setEdges,
  setSelectedNode,
  setHoveredNode,
  setHoveredEdge,
  setEditFormData,
  filterText,
  maxDepth,
  visibleTypes,
  visibleTypesRef,
  rfInstance,
  refreshKey,
  graphVersion,
  triggerRefresh,
  setGraphVersion,
}: UseGraphLayoutProps) {
  const actualRefreshKey = refreshKey ?? graphVersion ?? 0;
  const internalVisibleTypesRef = useRef<Set<string>>(visibleTypes || new Set(FILTERABLE_NODE_TYPES));
  if (visibleTypes) internalVisibleTypesRef.current = visibleTypes;
  const effectiveVisibleTypesRef = visibleTypesRef || internalVisibleTypesRef;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const prevFilterForFitRef = useRef<string | null>(null);
  const hasInitialFitRef = useRef<boolean>(false);
  const isInitialMountRef = useRef<boolean>(true);
  const lastFetchedFilterRef = useRef<string | null>(null);
  const lastFetchedDepthRef = useRef<number | null>(null);
  // rfInstance 초기화(onInit) 시점에 초기 그래프 조회 요청이 abort/재호출되지 않도록 ref로 참조합니다.
  const rfInstanceRef = useRef<ReactFlowInstance<CoverageNode, CoverageEdge> | null>(rfInstance);
  rfInstanceRef.current = rfInstance;

  /**
   * Contains/Has 엣지가 삭제되거나 다른 타입으로 바뀌었을 때 자식 노드의 parentId/extent를 해제하고,
   * 부모 상대 좌표를 절대 캔버스 좌표로 복원하며, 남은 자식이 없는 부모 컨테이너의 스타일/hasChildren을 초기화합니다.
   */
  const unparentNodesOnContainsDelete = useCallback((deletedContains: CoverageEdge[], remainingEdges: CoverageEdge[]) => {
    if (deletedContains.length === 0) return;
    const unparentedTargets = new Set(deletedContains.map(e => e.target));
    const parentsWithRemaining = new Set(
      remainingEdges
        .filter(rem => {
          const rt = String(rem.data?.type || rem.label || '').toLowerCase();
          return rt === 'contains' || rt === 'has';
        })
        .map(rem => rem.source)
    );
    const affectedParents = new Set(deletedContains.map(e => e.source));
    setNodes(nds => {
      const parentPosMap = new Map<string, { x: number; y: number }>();
      nds.forEach(p => {
        if (affectedParents.has(p.id)) {
          parentPosMap.set(p.id, { x: p.position?.x || 0, y: p.position?.y || 0 });
        }
      });
      return nds.map(n => {
        if (unparentedTargets.has(n.id)) {
          const type = n.data?.label || 'Data';
          const isGlobal = isNodeGlobal(n.data);
          const isHiddenByFilter = isGlobal || (FILTERABLE_NODE_TYPES.has(type) && !effectiveVisibleTypesRef.current.has(type));
          const parentPos = n.parentId ? parentPosMap.get(n.parentId) : undefined;
          const absPosition = parentPos
            ? { x: parentPos.x + (n.position?.x || 0), y: parentPos.y + (n.position?.y || 0) }
            : n.position;
          return { ...n, position: absPosition, parentId: undefined, extent: undefined, hidden: isHiddenByFilter };
        }
        if (affectedParents.has(n.id) && !parentsWithRemaining.has(n.id)) {
          const restStyle = { ...(n.style || {}) };
          delete restStyle.width;
          delete restStyle.height;
          delete restStyle.minHeight;
          return { ...n, style: restStyle, data: { ...n.data, hasChildren: false, isCollapsed: false, expandedStyle: undefined, childSummary: undefined, impactedChildCount: 0 } };
        }
        return n;
      });
    });
  }, [setNodes, effectiveVisibleTypesRef]);

  // Main graph fetching effect with debounce and abort controller
  useEffect(() => {
    const controller = new AbortController();

    const fetchGraph = async () => {
      // If only maxDepth changed and there is no filter text, the backend will return the exact same full graph anyway.
      // Skip the fetch to avoid ruining the user's manual graph layout.
      if (!isInitialMountRef.current && 
          filterText === '' && 
          lastFetchedFilterRef.current === '' && 
          lastFetchedDepthRef.current !== maxDepth) {
        lastFetchedDepthRef.current = maxDepth;
        return;
      }

      try {
        setLoading(true);
        lastFetchedFilterRef.current = filterText;
        lastFetchedDepthRef.current = maxDepth;
        isInitialMountRef.current = false;

        const isFilterChange = prevFilterForFitRef.current !== filterText;
        const shouldFitView = !hasInitialFitRef.current || isFilterChange;
        const preFetchNodeIds = new Set(nodesRef.current.map(n => n.id));

        const data = await api.nodes.fetchGraph(filterText, maxDepth, controller.signal);
        if (controller.signal.aborted) return;

        const initialNodes: CoverageNode[] = data.nodes.map((n: ApiNode) => {
          const type = n.label || 'Data';
          const isGlobal = isNodeGlobal(n);
          const isHiddenByFilter = isGlobal || (FILTERABLE_NODE_TYPES.has(type) && !effectiveVisibleTypesRef.current.has(type));
          const statusCls = `status-${(n.test_status || 'untested').toLowerCase()}`;
          const isManualOverride = Boolean(n.is_manual_override || n.properties?.is_manual_override === true || n.properties?.is_manual_override === 'true');
          const overrideReason = n.override_reason ?? (typeof n.properties?.override_reason === 'string' ? n.properties.override_reason : undefined);
          const hydratedProps = {
            ...(n.properties || {}),
            ...(isManualOverride ? { is_manual_override: true, ...(overrideReason ? { override_reason: overrideReason } : {}) } : {}),
          };
          return {
            id: n.id,
            data: {
              id: n.id,
              label: n.label,
              name: n.name,
              aliases: n.aliases || [],
              test_status: (n.test_status as CoverageNodeData['test_status']) || 'Untested',
              is_manual_override: isManualOverride,
              override_reason: overrideReason,
              properties: hydratedProps,
              badges: [],
              hasChildren: false,
              isCollapsed: false,
              impactedChildCount: 0,
            },
            type: 'custom',
            selected: !isCreatingNodeRef?.current && selectedNodeRef?.current?.id === n.id,
            position: { x: 0, y: 0 },
            className: statusCls,
            hidden: isHiddenByFilter,
          };
        });

        const edgeBundles: Record<string, ApiEdge[]> = {};
        const nodeMap = new Map<string, CoverageNode>(initialNodes.map(n => [n.id, n]));

        for (const e of data.edges) {
          const sourceNode = nodeMap.get(e.source);
          const targetNode = nodeMap.get(e.target);
          const isSourceGlobal = isNodeGlobal(sourceNode?.data);
          const isTargetGlobal = isNodeGlobal(targetNode?.data);
          const isBadgeEdge = isSourceGlobal || isTargetGlobal;

          if (isBadgeEdge) {
            const hostNode = isSourceGlobal ? targetNode : sourceNode;
            const globalNode = isSourceGlobal ? sourceNode : targetNode;
            if (hostNode && globalNode) {
              if (!hostNode.data.badges) hostNode.data.badges = [];
              hostNode.data.badges.push({
                ...globalNode.data,
                id: globalNode.id,
                edgeId: e.id,
                edgeType: e.type,
                edgeSource: e.source,
                edgeTarget: e.target,
                test_status: (e.test_status as CoverageNodeData['test_status']) || 'Untested',
                properties: { ...(globalNode.data?.properties || {}), ...(e.properties || {}) },
              });
            }
          }

          const eTypeLower = (e.type || '').toLowerCase();
          if (eTypeLower === 'contains' || eTypeLower === 'has') {
            const parentId = nodeMap.get(e.source);
            const childNode = nodeMap.get(e.target);
            if (parentId && childNode) {
              childNode.parentId = e.source;
              childNode.extent = parentId.hidden ? undefined : 'parent';
              parentId.data.hasChildren = true;
            }
          }

          // CONTAINS_EDGE_DISAPPEARANCE_BUG_SPEC 5.1:
          // 배지(Global Node) 엣지만 노드 내부 칩으로 흡수하고, Contains/Has 엣지는 캔버스에 렌더링되도록 번들에 포함합니다.
          if (!isBadgeEdge) {
            const key = e.source < e.target ? `${e.source}→${e.target}` : `${e.target}→${e.source}`;
            if (!edgeBundles[key]) edgeBundles[key] = [];
            edgeBundles[key].push(e);
          }
        }

        // Sort initialNodes so parents come before children for React Flow parent-child rendering
        initialNodes.sort((a, b) => {
          if (a.parentId && !b.parentId) return 1;
          if (!a.parentId && b.parentId) return -1;
          return 0;
        });

        // 부모 노드의 childSummary를 초기 로드 시점에 단일 O(N) 패스로 미리 계산하여 마운트 직후 불필요한 setNodes 재호출을 방지합니다.
        const childrenByParent = new Map<string, CoverageNode[]>();
        initialNodes.forEach(c => {
          if (c.parentId) {
            let list = childrenByParent.get(c.parentId);
            if (!list) {
              list = [];
              childrenByParent.set(c.parentId, list);
            }
            list.push(c);
          }
        });

        const collapsedParentIds = new Set<string>();
        initialNodes.forEach(n => {
          if (n.data?.hasChildren) {
            const children = childrenByParent.get(n.id) || [];
            const total = children.length;
            let passed = 0;
            let failed = 0;
            let blocked = 0;
            for (const c of children) {
              const st = c.data?.test_status;
              if (st === 'Passed') passed += 1;
              else if (st === 'Failed') failed += 1;
              else if (st === 'Blocked') blocked += 1;
            }
            n.data.childSummary = { total, passed, failed, blocked };
            const rawCollapsed = n.data.properties?.is_collapsed;
            if (rawCollapsed === true || rawCollapsed === 'true') {
              n.data.isCollapsed = true;
              collapsedParentIds.add(n.id);
            }
          }
        });
        if (collapsedParentIds.size > 0) {
          initialNodes.forEach(n => {
            if (n.parentId && collapsedParentIds.has(n.parentId)) {
              n.hidden = true;
            }
          });
        }

        const rawEdges: CoverageEdge[] = [];
        Object.values(edgeBundles).forEach((bundle) => {
          bundle.forEach((e) => {
            const eTypeLower = (e.type || '').toLowerCase();
            const isContainsEdge = eTypeLower === 'contains' || eTypeLower === 'has';
            const edgeStatus = (e.test_status || 'untested').toLowerCase();
            rawEdges.push({
              id: e.id,
              source: e.source,
              target: e.target,
              label: e.type,
              data: {
                type: e.type,
                action: e.action ?? (typeof e.properties?.action === 'string' ? e.properties.action : undefined),
                test_status: (e.test_status as CoverageNodeData['test_status']) || 'Untested',
                properties: e.properties,
              },
              type: 'floating',
              className: `${isContainsEdge ? 'edge-contains ' : ''}status-${edgeStatus}`,
              style: { strokeWidth: 2 },
            });
          });
        });

        const initialEdges = calculateEdgeBundling(rawEdges);
        const prevNodesMap = new Map(nodesRef.current.map(n => [n.id, n]));

        // Fast-Path Hydration:
        // 가시 루트 노드 전부가 이미 저장된 영속 좌표(layout_x, layout_y) 또는 보존 가능한 이전 화면 좌표를 가지고 있다면,
        // 메인 스레드를 블로킹하는 ELK 전체 레이아웃을 건너뛰고 부모 내부 서브플로우 치수만 동기(<1ms)로 계산합니다.
        const hasSavedRootCoords = (nd: CoverageNode): boolean => {
          const rx = nd.data?.properties?.layout_x;
          const ry = nd.data?.properties?.layout_y;
          const nx = typeof rx === 'number' ? rx : (typeof rx === 'string' && rx.trim() !== '' ? Number(rx) : NaN);
          const ny = typeof ry === 'number' ? ry : (typeof ry === 'string' && ry.trim() !== '' ? Number(ry) : NaN);
          if (Number.isFinite(nx) && Number.isFinite(ny)) return true;
          if (!shouldFitView) {
            const prev = prevNodesMap.get(nd.id);
            if (prev && !prev.hidden && !prev.parentId && prev.position) return true;
          }
          return false;
        };

        const visibleRootNodes = initialNodes.filter(n => !n.parentId && !n.hidden);
        const canSkipElk = visibleRootNodes.length > 0 && visibleRootNodes.every(hasSavedRootCoords);

        let layoutedNodes: CoverageNode[];
        let layoutedEdges: CoverageEdge[];
        if (canSkipElk) {
          layoutedNodes = layoutSubflowChildren(initialNodes).newNodes;
          layoutedEdges = initialEdges;
        } else {
          const elkRes = await getLayoutedElements(initialNodes, initialEdges);
          layoutedNodes = elkRes.nodes;
          layoutedEdges = elkRes.edges;
        }

        if (controller.signal.aborted) return;
        // 루트 노드의 영속화된 수동 배치 좌표(layout_x, layout_y) 및 부모 접힘 스타일(isCollapsed) 복원
        const hydratedLayoutNodes: CoverageNode[] = layoutedNodes.map(ln => {
          let nextNode = ln;
          if (!ln.parentId && ln.data?.hasChildren && ln.data?.isCollapsed) {
            nextNode = {
              ...nextNode,
              style: { ...(nextNode.style || {}), width: 280, height: 'auto', minHeight: 110 },
              data: { ...nextNode.data, expandedStyle: nextNode.style },
            };
          }
          if (!ln.parentId) {
            const rawX = ln.data?.properties?.layout_x;
            const rawY = ln.data?.properties?.layout_y;
            const numX = typeof rawX === 'number' ? rawX : (typeof rawX === 'string' && rawX.trim() !== '' ? Number(rawX) : NaN);
            const numY = typeof rawY === 'number' ? rawY : (typeof rawY === 'string' && rawY.trim() !== '' ? Number(rawY) : NaN);
            if (Number.isFinite(numX) && Number.isFinite(numY)) {
              nextNode = { ...nextNode, position: { x: numX, y: numY } };
            }
          }
          return nextNode;
        });

        // 백그라운드 triggerRefresh() 시에는 기존 루트 노드들의 위치를 그대로 유지하여 캔버스 점프를 방지합니다.
        let finalNodes: CoverageNode[] = hydratedLayoutNodes;
        if (!shouldFitView && prevNodesMap.size > 0) {
          const preservedPositions: Array<{ x: number; y: number }> = [];
          finalNodes = hydratedLayoutNodes.map(ln => {
            const prevNode = prevNodesMap.get(ln.id);
            const isSelected = !isCreatingNodeRef?.current && selectedNodeRef?.current?.id === ln.id;
            if (prevNode && !prevNode.hidden && !prevNode.parentId && !ln.parentId && prevNode.position) {
              let posX = prevNode.position.x;
              let posY = prevNode.position.y;
              let step = 0;
              while (
                preservedPositions.some(
                  p => Math.abs(p.x - posX) < 40 && Math.abs(p.y - posY) < 40
                )
              ) {
                step += 1;
                posX = prevNode.position.x + (step % 3) * 300;
                posY = prevNode.position.y + Math.floor(step / 3) * 150;
              }
              const safePos = { x: posX, y: posY };
              preservedPositions.push(safePos);
              return { ...ln, position: safePos, selected: isSelected };
            }
            return { ...ln, selected: isSelected };
          });
          if (preservedPositions.length > 0) {
            let maxPreservedX = Math.max(...preservedPositions.map(p => p.x));
            finalNodes = finalNodes.map(ln => {
              const prevNode = prevNodesMap.get(ln.id);
              const isNewlyVisibleRoot = !ln.hidden && !ln.parentId && (!prevNode || prevNode.hidden || Boolean(prevNode.parentId));
              if (isNewlyVisibleRoot) {
                const collides = preservedPositions.some(
                  p => Math.abs(p.x - ln.position.x) < 260 && Math.abs(p.y - ln.position.y) < 140
                );
                if (collides) {
                  maxPreservedX += 380;
                  const newPos = { x: maxPreservedX, y: preservedPositions[0].y };
                  preservedPositions.push(newPos);
                  return { ...ln, position: newPos };
                }
              }
              return ln;
            });
          }
        }

        if (!isFilterChange) {
          const finalNodeIdSet = new Set(finalNodes.map(n => n.id));
          const concurrentNewNodes = nodesRef.current.filter(
            n => !preFetchNodeIds.has(n.id) && !finalNodeIdSet.has(n.id)
          );
          if (concurrentNewNodes.length > 0) {
            finalNodes = [...finalNodes, ...concurrentNewNodes];
          }
        }

        if (setHoveredNode) setHoveredNode(null);
        if (setHoveredEdge) setHoveredEdge(null);
        nodesRef.current = finalNodes;
        setNodes(finalNodes);
        setEdges(layoutedEdges);
        if (!isCreatingNodeRef?.current && selectedNodeRef?.current?.id) {
          const matchedNode = finalNodes.find(n => n.id === selectedNodeRef.current?.id);
          if (matchedNode) {
            selectedNodeRef.current = matchedNode;
            if (setSelectedNode) setSelectedNode(matchedNode);
            if (setEditFormData) {
              setEditFormData({
                id: matchedNode.id,
                label: matchedNode.data?.label || 'Node',
                name: matchedNode.data?.name || '',
                aliases: matchedNode.data?.aliases || [],
                description: matchedNode.data?.description || '',

                test_status: matchedNode.data?.test_status || 'Untested',
                properties: { ...(matchedNode.data?.properties || {}) },
                type: 'node',
              });
            }
          }
        }
        setError(null);

        // 초기 로드 또는 필터 변경 시에만 fitView를 실행하고, 백그라운드 재조회(triggerRefresh)에서는 현재 뷰포트를 보존합니다.
        hasInitialFitRef.current = true;
        prevFilterForFitRef.current = filterText;
        if (shouldFitView) {
          setTimeout(() => {
            if (rfInstanceRef.current) rfInstanceRef.current.fitView({ padding: 0.2, duration: 600 });
          }, 50);
        }
      } catch (err: unknown) {
        // AbortController에 의한 정상적인 이전 요청 취소는 에러 토스트로 노출하지 않습니다.
        if (controller.signal.aborted || (err instanceof Error && err.name === 'AbortError')) {
          return;
        }
        if (err instanceof Error) {
          setError(err.message);
        } else {
          setError('Unknown error');
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      }
    };

    const debounceMs = isInitialMountRef.current ? 0 : 300;
    const timerId = setTimeout(() => {
      fetchGraph();
    }, debounceMs);

    return () => {
      clearTimeout(timerId);
      controller.abort();
    };
  }, [
    filterText,
    maxDepth,
    setNodes,
    setEdges,
    actualRefreshKey,
    nodesRef,
    selectedNodeRef,
    isCreatingNodeRef,
    setSelectedNode,
    setHoveredNode,
    setHoveredEdge,
    effectiveVisibleTypesRef,
    // rfInstance는 ref(rfInstanceRef)로 참조하므로 의존성에서 제외하여 마운트 직후 불필요한 abort를 방지합니다.
    setGraphVersion,
    setEditFormData,
  ]);

  // Performance Optimization: Decouple child summary calculation from drag positions
  const nodesStructuralKey = useMemo(
    () => nodes.map(n => `${n.id}:${n.parentId || ''}:${n.data?.isCollapsed ? 1 : 0}`).join('|'),
    [nodes]
  );
  const nodesStatusKey = useMemo(
    () => nodes.map(n => `${n.id}:${n.data?.test_status || ''}:${n.data?.is_manual_override ? 1 : 0}`).join('|'),
    [nodes]
  );

  // 부모 노드의 하위 자식 상태 요약(childSummary)을 자식 상태 변경 시 자동 동기화 (Spec 4.1)
  // Single-pass O(N) child summary sync keyed on structural & status keys
  useEffect(() => {
    setNodes(nds => {
      if (nds.some(n => !n.hidden && (!n.measured?.width || !n.measured?.height))) {
        return nds;
      }

      // Compute child counts in a single O(N) pass
      const summaryMap = new Map<string, { total: number; passed: number; failed: number; blocked: number }>();
      for (const n of nds) {
        if (n.parentId) {
          let entry = summaryMap.get(n.parentId);
          if (!entry) {
            entry = { total: 0, passed: 0, failed: 0, blocked: 0 };
            summaryMap.set(n.parentId, entry);
          }
          entry.total += 1;
          const st = n.data?.test_status;
          if (st === 'Passed') entry.passed += 1;
          else if (st === 'Failed') entry.failed += 1;
          else if (st === 'Blocked') entry.blocked += 1;
        }
      }

      let changed = false;
      const next = nds.map(n => {
        if (!n.data?.hasChildren) return n;
        const entry = summaryMap.get(n.id) || { total: 0, passed: 0, failed: 0, blocked: 0 };
        const prev = n.data?.childSummary;
        if (!prev || prev.total !== entry.total || prev.passed !== entry.passed || prev.failed !== entry.failed || prev.blocked !== entry.blocked) {
          changed = true;
          return { ...n, data: { ...n.data, childSummary: entry } };
        }
        return n;
      });
      return changed ? next : nds;
    });
  }, [nodesStructuralKey, nodesStatusKey, setNodes]);

  /**
   * Selection subset or full layout execution
   */
  const relayoutFocused = useCallback(async () => {
    // 1. Check if there is any active focus (selected or highlighted)
    const focusedNodes = nodes.filter(n =>
      !n.hidden && (n.selected || (n.className && (n.className.includes('active') || n.className.includes('related'))))
    );

    // 2. Determine which nodes to layout
    const nodesToLayout = focusedNodes.length >= 2 ? [...focusedNodes] : nodes.filter(n => !n.hidden);

    if (focusedNodes.length >= 2) {
      // Ensure we include all children of any focused parent, and the parent of any focused child
      const targetIds = new Set(nodesToLayout.map(n => n.id));
      let added = true;
      while (added) {
        added = false;
        nodes.forEach(n => {
          if (!n.hidden && !targetIds.has(n.id)) {
            if ((n.parentId && targetIds.has(n.parentId)) || nodesToLayout.some(tn => tn.parentId === n.id)) {
              targetIds.add(n.id);
              nodesToLayout.push(n);
              added = true;
            }
          }
        });
      }
    }

    if (nodesToLayout.length >= 2) {
      const targetIds = new Set(nodesToLayout.map(n => n.id));
      const targetEdges = edges.filter(e => targetIds.has(e.source) && targetIds.has(e.target));

      // Run ELK on the subset
      const { nodes: layouted } = await getLayoutedElements(nodesToLayout, targetEdges);

      // Keep the group at its original top-left to avoid jumping (루트 노드만 절대 좌표 기준으로 오프셋 계산)
      const rootNodesBefore = nodesToLayout.filter(n => !n.parentId);
      const rootNodesAfter = layouted.filter(n => !n.parentId);
      const minX = rootNodesBefore.length > 0 ? Math.min(...rootNodesBefore.map(n => n.position.x)) : 0;
      const minY = rootNodesBefore.length > 0 ? Math.min(...rootNodesBefore.map(n => n.position.y)) : 0;
      const newMinX = rootNodesAfter.length > 0 ? Math.min(...rootNodesAfter.map(n => n.position.x)) : 0;
      const newMinY = rootNodesAfter.length > 0 ? Math.min(...rootNodesAfter.map(n => n.position.y)) : 0;
      const offsetX = focusedNodes.length >= 2 ? minX - newMinX : 0;
      const offsetY = focusedNodes.length >= 2 ? minY - newMinY : 0;
      // 위에서 rootNodesBefore/rootNodesAfter 기준으로 이미 계산됨






      // Build position map
      // 자식 노드(parentId 존재)는 부모 내부 상대 좌표를 사용하므로 전역 오프셋(offsetX/offsetY)을 더하지 않습니다.
      const layoutedMap = new Map(
        layouted.map(n => [
          n.id,
          {
            position: n.parentId
              ? { x: n.position.x, y: n.position.y }
              : { x: n.position.x + offsetX, y: n.position.y + offsetY },
            style: n.style,
          },
        ])
      );

      // Update positions
      if (focusedNodes.length >= 2) {
        const savedBatch = rootNodesAfter.map(rn => ({
          id: rn.id,
          x: rn.position.x + offsetX,
          y: rn.position.y + offsetY,
        }));
        if (savedBatch.length > 0) {
          void api.nodes.savePositions({ positions: savedBatch }).catch(() => {});
        }
      } else {
        void api.nodes.savePositions({ positions: [], reset: true }).catch(() => {});
      }

      setNodes(nds => nds.map(n => {
        if (layoutedMap.has(n.id)) {
          const updated = layoutedMap.get(n.id)!;
          if (!n.parentId && focusedNodes.length < 2) {
            const cleanedProps = { ...(n.data?.properties || {}) };
            delete cleanedProps.layout_x;
            delete cleanedProps.layout_y;
            return {
              ...n,
              position: updated.position,
              style: updated.style ?? n.style,
              data: { ...n.data, properties: cleanedProps },
            };
          }
          if (!n.parentId && focusedNodes.length >= 2) {
            return {
              ...n,
              position: updated.position,
              style: updated.style ?? n.style,
              data: {
                ...n.data,
                properties: {
                  ...(n.data?.properties || {}),
                  layout_x: updated.position.x,
                  layout_y: updated.position.y,
                },
              },
            };
          }
          return { ...n, position: updated.position, style: updated.style ?? n.style };

        }
        return n;
      }));
    } else {
      // Full layout if less than 2 focused
      void api.nodes.savePositions({ positions: [], reset: true }).catch(() => {});
      if (triggerRefresh) triggerRefresh();
    }
  }, [nodes, edges, setNodes, triggerRefresh]);

  return {
    loading,
    error,
    setError,
    unparentNodesOnContainsDelete,
    relayoutFocused,
    nodesStructuralKey,
    nodesStatusKey,
  };
}
