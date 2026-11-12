import { useRef, useCallback, useEffect } from 'react';
import type { Dispatch, SetStateAction, MutableRefObject } from 'react';
import type { CoverageNode, CoverageEdge, StatusName } from '../types/graph';
import type { UndoAction, EditFormData } from '../types/ui';
import { calculateEdgeBundling } from '../utils/edgeBundling';
import { markLocalMutation } from '../api/client';
import { t } from '../locales/koKR';

interface UseUndoStackProps {
  nodesRef?: MutableRefObject<CoverageNode[]>;
  edgesRef: MutableRefObject<CoverageEdge[]>;
  selectedNodeRef: MutableRefObject<CoverageNode | null>;
  selectedEdge: CoverageEdge | null;
  setNodes: Dispatch<SetStateAction<CoverageNode[]>>;
  setEdges: Dispatch<SetStateAction<CoverageEdge[]>>;
  setSelectedNode: Dispatch<SetStateAction<CoverageNode | null>>;
  setSelectedEdge: Dispatch<SetStateAction<CoverageEdge | null>>;
  setEditFormData: Dispatch<SetStateAction<EditFormData>>;
  setPinnedFocusNodeId: Dispatch<SetStateAction<string | null>>;
  triggerRefresh: () => void;
  syncStatusesFromServer: () => Promise<void>;
  unparentNodesOnContainsDelete: (deletedContains: CoverageEdge[], remainingEdges: CoverageEdge[]) => void;
  setErrorToast: (msg: string | null) => void;
}

export function useUndoStack({
  nodesRef,
  edgesRef,
  selectedNodeRef,
  selectedEdge,
  setNodes,
  setEdges,
  setSelectedNode,
  setSelectedEdge,
  setEditFormData,
  setPinnedFocusNodeId,
  triggerRefresh,
  syncStatusesFromServer,
  unparentNodesOnContainsDelete,
  setErrorToast,
}: UseUndoStackProps) {
  // Undo Stack
  const actionHistory = useRef<UndoAction[]>([]);
  const redoHistory = useRef<UndoAction[]>([]);

  const remapUndoStackId = useCallback((
    stack: UndoAction[],
    oldId: string,
    newId: string,
    entityType: 'node' | 'edge'
  ): void => {
    if (!oldId || !newId || oldId === newId) return;

    stack.forEach(action => {
      if (entityType === 'node') {
        if (action.id === oldId) {
          action.id = newId;
        }
        if (action.nodeData && action.nodeData.id === oldId) {
          action.nodeData.id = newId;
        }
        if (Array.isArray(action.nodeIds)) {
          action.nodeIds = action.nodeIds.map((nid: string) => (nid === oldId ? newId : nid));
        }
        if (Array.isArray(action.connectedEdges)) {
          action.connectedEdges.forEach((e: CoverageEdge) => {
            if (e.source === oldId) e.source = newId;
            if (e.target === oldId) e.target = newId;
          });
        }
        if (action.edgeData) {
          if (action.edgeData.source === oldId) action.edgeData.source = newId;
          if (action.edgeData.target === oldId) action.edgeData.target = newId;
        }
        if (action.badgeRestore && action.badgeRestore.hostNodeId === oldId) {
          action.badgeRestore.hostNodeId = newId;
        }
        if (action.badgeRestore && action.badgeRestore.badge.id === oldId) {
          action.badgeRestore.badge.id = newId;
        }
      } else if (entityType === 'edge') {
        if (action.id === oldId) {
          action.id = newId;
        }
        if (action.edgeData && action.edgeData.id === oldId) {
          action.edgeData.id = newId;
        }
        if (action.badgeRestore && action.badgeRestore.badge.edgeId === oldId) {
          action.badgeRestore.badge.edgeId = newId;
        }
        if (Array.isArray(action.connectedEdges)) {
          action.connectedEdges.forEach((e: CoverageEdge) => {
            if (e.id === oldId) e.id = newId;
          });
        }
      }
    });
  }, []);

  const pushUndo = useCallback((action: UndoAction) => {
    actionHistory.current.push(action);
    if (actionHistory.current.length > 50) actionHistory.current.shift();
    redoHistory.current = [];
  }, []);

  const executeStackAction = useCallback(async (
    action: UndoAction,
    inverseStack: UndoAction[],
    originStack: UndoAction[]
  ) => {
    markLocalMutation();
    try {
      let inverseAction: UndoAction | null = null;

      if (action.type === 'CREATE_NODE') {
        const currentNode = nodesRef?.current.find(n => n.id === action.id);
        const connectedEdges = edgesRef.current.filter(e => e.source === action.id || e.target === action.id);
        const snapNodeData: Record<string, unknown> = action.nodeData || {
          label: currentNode?.data?.label || 'Node',
          name: currentNode?.data?.name || '',
          aliases: currentNode?.data?.aliases || [],
          description: currentNode?.data?.description || '',
          test_status: currentNode?.data?.test_status || 'Untested',
          properties: { ...(currentNode?.data?.properties || {}) },
        };
        const res = await fetch(`/api/nodes/${encodeURIComponent(action.id!)}`, { method: 'DELETE' });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to undo node creation');
        }
        inverseAction = {
          type: 'DELETE_NODE',
          id: action.id,
          nodeData: snapNodeData,
          connectedEdges,
        };
        setNodes(nds => nds.filter(n => n.id !== action.id));
        setEdges(eds => eds.filter(e => e.source !== action.id && e.target !== action.id));
        if (selectedNodeRef.current?.id === action.id) {
          setSelectedNode(null);
          setEditFormData({});
        }
      } else if (action.type === 'UPDATE_NODE') {
        const prevData = action.previousData || action.oldData;
        const currentNode = nodesRef?.current.find(n => n.id === action.id);
        const forwardSnap: Record<string, unknown> | undefined = currentNode
          ? {
              label: currentNode.data?.label || 'Node',
              name: currentNode.data?.name || '',
              aliases: currentNode.data?.aliases || [],
              description: currentNode.data?.description || '',
              test_status: currentNode.data?.test_status || 'Untested',
              properties: { ...(currentNode.data?.properties || {}) },
            }
          : undefined;

        const res = await fetch(`/api/nodes/${encodeURIComponent(action.id!)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(prevData)
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to undo node update');
        }
        if (forwardSnap) {
          inverseAction = {
            type: 'UPDATE_NODE',
            id: action.id,
            previousData: forwardSnap,
            oldData: forwardSnap,
          };
        }

        const restoredStatus = String(prevData?.test_status || 'untested').toLowerCase();
        setNodes(nds => nds.map(n => {
          if (n.id !== action.id) {
            if (Array.isArray(n.data?.badges) && n.data.badges.some(b => b.id === action.id)) {
              const nextBadges = n.data.badges.map(b =>
                b.id === action.id ? { ...b, ...prevData } : b
              );
              return { ...n, data: { ...n.data, badges: nextBadges } };
            }
            return n;
          }
          const baseCls = (n.className || '').replace(/\bstatus-[a-z]+\b/g, '').trim();
          const nextCls = `${baseCls} status-${restoredStatus}`.trim();
          return {
            ...n,
            className: nextCls,
            data: { ...n.data, ...prevData }
          };
        }));

        setSelectedNode(prev => {
          if (!prev || prev.id !== action.id) return prev;
          const baseCls = (prev.className || '').replace(/\bstatus-[a-z]+\b/g, '').trim();
          const nextCls = `${baseCls} status-${restoredStatus}`.trim();
          return {
            ...prev,
            className: nextCls,
            data: { ...prev.data, ...prevData }
          };
        });

        // Position doesn't matter for edit panel
        setEditFormData(prev => {
          if (prev.id !== action.id || prev.type !== 'node') return prev;
          return {
            ...prev,
            ...prevData,
            status: (prevData?.test_status as string) || prev.status,
            aliases: Array.isArray(prevData?.aliases)
              ? prevData.aliases.join(', ')
              : ((prevData?.aliases as string) ?? prev.aliases)
          };
        });
      } else if (action.type === 'DELETE_NODE') {
        const res = await fetch('/api/nodes', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(action.nodeData)
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to recreate node during undo');
        }
        const newId = await res.json();
        const oldId = action.id!;

        remapUndoStackId(actionHistory.current, oldId, newId, 'node');
        remapUndoStackId(redoHistory.current, oldId, newId, 'node');

        for (const edge of (action.connectedEdges || [])) {
          const edgePayload = {
            source: edge.source === oldId ? newId : edge.source,
            target: edge.target === oldId ? newId : edge.target,
            type: edge.label || edge.data?.type || 'RELATED',
            action: edge.data?.action,
            test_status: edge.data?.test_status || 'Untested',
            properties: edge.data?.properties || {}
          };
          const eRes = await fetch('/api/edges', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(edgePayload)
          });
          if (eRes.ok) {
            const newEdgeId = await eRes.json();
            if (edge.id && newEdgeId) {
              remapUndoStackId(actionHistory.current, edge.id, newEdgeId, 'edge');
              remapUndoStackId(redoHistory.current, edge.id, newEdgeId, 'edge');
            }
          }
        }
        inverseAction = {
          type: 'CREATE_NODE',
          id: newId,
          nodeData: action.nodeData,
        };
        // New node needs layout
        triggerRefresh();
      } else if (action.type === 'CREATE_EDGE') {
        const targetEdge = edgesRef.current.find(e => e.id === action.id);
        let badgeHostId: string | undefined = action.badgeRestore?.hostNodeId;
        let matchedBadge = action.badgeRestore?.badge;
        if (!matchedBadge && nodesRef?.current) {
          for (const nd of nodesRef.current) {
            const found = nd.data?.badges?.find(b => b.edgeId === action.id);
            if (found) {
              badgeHostId = nd.id;
              matchedBadge = found;
              break;
            }
          }
        }
        const snapEdgeData: Record<string, unknown> = action.edgeData || (targetEdge
          ? {
              source: targetEdge.source,
              target: targetEdge.target,
              type: targetEdge.label || targetEdge.data?.type || 'Transition',
              action: targetEdge.data?.action,
              test_status: targetEdge.data?.test_status || 'Untested',
              properties: targetEdge.data?.properties || {},
            }
          : {
              source: matchedBadge?.edgeSource || badgeHostId || '',
              target: matchedBadge?.edgeTarget || matchedBadge?.id || '',
              type: matchedBadge?.edgeType || 'Depends_On',
              test_status: matchedBadge?.test_status || 'Untested',
              properties: matchedBadge?.properties || {},
            });

        const eType = String(targetEdge?.data?.type || targetEdge?.label || snapEdgeData.type || '').toLowerCase();
        const res = await fetch(`/api/edges/${encodeURIComponent(action.id!)}`, { method: 'DELETE' });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to undo edge creation');
        }
        if (snapEdgeData.source && snapEdgeData.target) {
          inverseAction = {
            type: 'DELETE_EDGE',
            id: action.id,
            edgeData: snapEdgeData,
            ...(badgeHostId && matchedBadge ? { badgeRestore: { hostNodeId: badgeHostId, badge: matchedBadge } } : {}),
          };
        }
        const nextEds = edgesRef.current.filter(e => e.id !== action.id);
        setEdges(nextEds);
        if (badgeHostId || matchedBadge) {
          setNodes(nds => nds.map(n => {
            if (!n.data?.badges) return n;
            const filtered = n.data.badges.filter(b => b.edgeId !== action.id);
            return filtered.length !== n.data.badges.length ? { ...n, data: { ...n.data, badges: filtered } } : n;
          }));
        }
        if (targetEdge && (eType === 'contains' || eType === 'has')) {
          unparentNodesOnContainsDelete([targetEdge], nextEds);
        }
        if (selectedEdge?.id === action.id) {
          setSelectedEdge(null);
          setEditFormData({});
        }
      } else if (action.type === 'UPDATE_EDGE') {
        const prevData = action.previousData || action.oldData || {};
        const currentEdge = edgesRef.current.find(e => e.id === action.id);
        let currentBadgeStatus: StatusName | undefined;
        let currentBadgeEdgeType: string | undefined;
        if (!currentEdge && nodesRef?.current) {
          for (const nd of nodesRef.current) {
            const b = nd.data?.badges?.find(bd => bd.edgeId === action.id);
            if (b) {
              currentBadgeStatus = b.test_status;
              currentBadgeEdgeType = b.edgeType;
              break;
            }
          }
        }
        const forwardEdgeSnap: Record<string, unknown> = currentEdge
          ? {
              type: currentEdge.data?.type || currentEdge.label || 'Transition',
              action: currentEdge.data?.action || '',
              test_status: currentEdge.data?.test_status || 'Untested',
              properties: currentEdge.data?.properties || {},
            }
          : {
              ...(currentBadgeEdgeType ? { type: currentBadgeEdgeType } : {}),
              test_status: currentBadgeStatus || 'Untested',
            };

        const prevType = String(currentEdge?.data?.type || currentEdge?.label || '').toLowerCase();
        const nextType = String(prevData.type || prevType).toLowerCase();
        const wasContains = prevType === 'contains' || prevType === 'has';
        const isNowContains = nextType === 'contains' || nextType === 'has';

        const res = await fetch(`/api/edges/${encodeURIComponent(action.id!)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(prevData)
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to undo edge update');
        }
        let newId = action.id!;
        try {
          const data = await res.json();
          if (data?.new_id) newId = data.new_id;
        } catch {
          // Gracefully keep previous ID if no new_id is returned
        }

        if (newId !== action.id) {
          remapUndoStackId(actionHistory.current, action.id!, newId, 'edge');
          remapUndoStackId(redoHistory.current, action.id!, newId, 'edge');
        }

        inverseAction = {
          type: 'UPDATE_EDGE',
          id: newId,
          previousData: forwardEdgeSnap,
          oldData: forwardEdgeSnap,
        };

        const restoredStatusName = ((prevData.test_status as StatusName) || currentEdge?.data?.test_status || 'Untested');
        const restoredEdgeStatus = String(restoredStatusName).toLowerCase();
        const nextEds = edgesRef.current.map(e => {
          if (e.id !== action.id) return e;
          const baseCls = (e.className || '').replace(/\b(edge-contains|status-[a-z-]+)\b/g, '').trim();
          const statusCls = `status-${restoredEdgeStatus}`;
          const nextCls = `${baseCls} ${statusCls}${isNowContains ? ' edge-contains' : ''}`.trim();
          return {
            ...e,
            id: newId,
            label: (prevData.type as string) || e.label,
            className: nextCls || undefined,
            data: {
              ...e.data,
              ...prevData,
              test_status: restoredStatusName,
            }
          };
        });
        setEdges(nextEds);
        setNodes(nds => nds.map(n => {
          if (!n.data?.badges || !n.data.badges.some(b => b.edgeId === action.id)) return n;
          return {
            ...n,
            data: {
              ...n.data,
              badges: n.data.badges.map(b =>
                b.edgeId === action.id ? { ...b, edgeId: newId, test_status: restoredStatusName } : b
              ),
            },
          };
        }));
        if (currentEdge && wasContains && !isNowContains) {
          unparentNodesOnContainsDelete([currentEdge], nextEds);
        }
        if (!wasContains && isNowContains) {
          triggerRefresh();
        }
      } else if (action.type === 'DELETE_EDGE') {
        const res = await fetch('/api/edges', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(action.edgeData)
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to recreate edge during undo');
        }
        const newEdgeId = await res.json();
        const oldEdgeId = action.id!;
        remapUndoStackId(actionHistory.current, oldEdgeId, newEdgeId, 'edge');
        remapUndoStackId(redoHistory.current, oldEdgeId, newEdgeId, 'edge');

        inverseAction = {
          type: 'CREATE_EDGE',
          id: newEdgeId,
          edgeData: action.edgeData,
          ...(action.badgeRestore
            ? {
                badgeRestore: {
                  hostNodeId: action.badgeRestore.hostNodeId,
                  badge: { ...action.badgeRestore.badge, edgeId: newEdgeId },
                },
              }
            : {}),
        };

        if (action.badgeRestore) {
          const { hostNodeId, badge } = action.badgeRestore;
          setNodes(nds => nds.map(n => {
            if (n.id !== hostNodeId) return n;
            const existingBadges = n.data?.badges || [];
            if (existingBadges.some(b => b.edgeId === newEdgeId)) return n;
            return {
              ...n,
              data: {
                ...n.data,
                badges: [
                  ...existingBadges,
                  {
                    ...badge,
                    edgeId: newEdgeId,
                    test_status: ((action.edgeData?.test_status as StatusName) || badge.test_status || 'Untested'),
                  },
                ],
              },
            };
          }));
        } else {
          const eType = String(action.edgeData?.type || '').toLowerCase();
          const isContains = eType === 'contains' || eType === 'has';
          const restoredStatusCls = `status-${String(action.edgeData?.test_status || 'untested').toLowerCase()}`;
          setEdges(eds => calculateEdgeBundling([...eds, {
            id: newEdgeId,
            source: (action.edgeData?.source as string) || '',
            target: (action.edgeData?.target as string) || '',
            label: (action.edgeData?.type as string) || '',
            type: 'floating',
            className: isContains ? `edge-contains ${restoredStatusCls}` : restoredStatusCls,
            data: { test_status: 'Untested', ...action.edgeData },
            style: { strokeWidth: 2 },
          }]));
          if (isContains) {
            setNodes(nds => nds.map(n => {
              if (n.id === action.edgeData?.target) {
                return { ...n, parentId: action.edgeData?.source as string, extent: 'parent' as const };
              }
              if (n.id === action.edgeData?.source) {
                return { ...n, data: { ...n.data, hasChildren: true } };
              }
              return n;
            }).sort((a, b) => (a.parentId && !b.parentId ? 1 : (!a.parentId && b.parentId ? -1 : 0))));
            setSelectedNode(prev => prev && prev.id === action.edgeData?.target ? { ...prev, parentId: action.edgeData?.source as string, extent: 'parent' as const } : prev);
            triggerRefresh();
          }
        }
      } else if (action.type === 'REVERSE_EDGE') {
        const currentEdge = edgesRef.current.find(e => e.id === action.id);
        const forwardSnap: Record<string, unknown> | null = currentEdge
          ? {
              source: currentEdge.source,
              target: currentEdge.target,
              type: currentEdge.label || currentEdge.data?.type || 'Transition',
              action: currentEdge.data?.action || '',
              test_status: currentEdge.data?.test_status || 'Untested',
              properties: currentEdge.data?.properties || {},
            }
          : null;
        const delRes = await fetch(`/api/edges/${encodeURIComponent(action.id!)}`, { method: 'DELETE' });
        if (!delRes.ok) {
          const err = await delRes.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to delete reversed edge during undo');
        }
        const createRes = await fetch('/api/edges', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(action.edgeData),
        });
        if (!createRes.ok) {
          const err = await createRes.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to restore original edge direction');
        }
        const restoredId = await createRes.json();
        remapUndoStackId(actionHistory.current, action.id!, restoredId, 'edge');
        remapUndoStackId(redoHistory.current, action.id!, restoredId, 'edge');
        if (forwardSnap) {
          inverseAction = {
            type: 'REVERSE_EDGE',
            id: restoredId,
            edgeData: forwardSnap,
          };
        }
        const eType = String(action.edgeData?.type || 'Transition');
        const isContains = eType.toLowerCase() === 'contains' || eType.toLowerCase() === 'has';
        const stName = ((action.edgeData?.test_status as StatusName) || 'Untested');
        const restoredEdge: CoverageEdge = {
          id: restoredId,
          source: (action.edgeData?.source as string) || '',
          target: (action.edgeData?.target as string) || '',
          label: eType,
          type: 'floating',
          className: `${isContains ? 'edge-contains ' : ''}status-${stName.toLowerCase()}`,
          data: {
            type: eType,
            action: (action.edgeData?.action as string) || '',
            test_status: stName,
            properties: (action.edgeData?.properties as Record<string, unknown>) || {},
          },
          style: { strokeWidth: 2 },
        };
        setEdges(eds => calculateEdgeBundling([...eds.filter(e => e.id !== action.id), restoredEdge]));
        if (selectedEdge?.id === action.id) {
          setSelectedEdge(restoredEdge);
          setEditFormData(prev => (prev.type === 'edge' ? {
            ...prev,
            id: restoredId,
            source: restoredEdge.source,
            target: restoredEdge.target,
          } : prev));
        }
        if (isContains || (currentEdge && ['contains', 'has'].includes(String(currentEdge.data?.type || currentEdge.label || '').toLowerCase()))) {
          triggerRefresh();
        }
      } else if (action.type === 'CLONE_SUBGRAPH') {
        const nodeIds: string[] = Array.isArray(action.nodeIds) ? action.nodeIds : (Array.isArray(action.createdNodeIds) ? action.createdNodeIds : []);
        if (nodeIds.length > 0) {
          for (const nid of nodeIds) {
            const res = await fetch(`/api/nodes/${encodeURIComponent(nid)}`, { method: 'DELETE' });
            if (!res.ok) {
              const err = await res.json().catch(() => ({}));
              throw new Error(err.detail || `Failed to undo cloned node ${nid}`);
            }
          }
          if (action.id) {
            inverseAction = {
              type: 'CLONE_SUBGRAPH',
              id: action.id,
              cloneTag: action.cloneTag,
              nodeIds: [],
            };
          }
          const deletedSet = new Set(nodeIds);
          setNodes(nds => nds.filter(n => !deletedSet.has(n.id)));
          setEdges(eds => eds.filter(e => !deletedSet.has(e.source) && !deletedSet.has(e.target)));
          if (selectedNodeRef.current && deletedSet.has(selectedNodeRef.current.id)) {
            selectedNodeRef.current = null;
            setSelectedNode(null);
          }
          setSelectedEdge(prev => (prev && (deletedSet.has(prev.source) || deletedSet.has(prev.target)) ? null : prev));
          setPinnedFocusNodeId(prev => (prev && deletedSet.has(prev) ? null : prev));
          triggerRefresh();
        } else if (action.id) {
          const res = await fetch(`/api/nodes/${encodeURIComponent(action.id)}/clone`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tag: action.cloneTag || '' }),
          });
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || 'Failed to redo subgraph clone');
          }
          const cloneRes = await res.json();
          inverseAction = {
            type: 'CLONE_SUBGRAPH',
            id: action.id,
            cloneTag: action.cloneTag,
            nodeIds: cloneRes.cloned_node_ids || [],
            createdNodeIds: cloneRes.cloned_node_ids || [],
          };
          triggerRefresh();
        }
      }

      if (inverseAction) {
        inverseStack.push(inverseAction);
        if (inverseStack.length > 50) inverseStack.shift();
      }
      await syncStatusesFromServer();
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : String(err);
      console.error('Undo/Redo execution failed:', message);
      originStack.push(action);
      setErrorToast(message || t.error.unknown);
    }
  }, [
    triggerRefresh,
    setNodes,
    setEdges,
    setSelectedNode,
    setSelectedEdge,
    setEditFormData,
    setPinnedFocusNodeId,
    syncStatusesFromServer,
    unparentNodesOnContainsDelete,
    selectedEdge,
    setErrorToast,
    nodesRef,
    edgesRef,
    selectedNodeRef,
    remapUndoStackId,
  ]);

  const handleUndo = useCallback(async () => {
    const action = actionHistory.current.pop();
    if (!action) return;
    await executeStackAction(action, redoHistory.current, actionHistory.current);
  }, [executeStackAction]);

  const handleRedo = useCallback(async () => {
    const action = redoHistory.current.pop();
    if (!action) return;
    await executeStackAction(action, actionHistory.current, redoHistory.current);
  }, [executeStackAction]);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
      const key = e.key.toLowerCase();
      if (key === 'z' && !e.shiftKey) {
        // Only undo if not typing in an input
        const activeEl = document.activeElement as HTMLElement | null;
        const tag = activeEl?.tagName?.toUpperCase();
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || activeEl?.isContentEditable) return;
        e.preventDefault();
        void handleUndo();
      } else if (key === 'y' || (key === 'z' && e.shiftKey)) {
        const activeEl = document.activeElement as HTMLElement | null;
        const tag = activeEl?.tagName?.toUpperCase();
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || activeEl?.isContentEditable) return;
        e.preventDefault();
        void handleRedo();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handleUndo, handleRedo]);

  return {
    actionHistory,
    redoHistory,
    pushUndo,
    handleUndo,
    handleRedo,
    remapUndoStackId,
  };
}
