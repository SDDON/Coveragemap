import ELK from 'elkjs/lib/elk.bundled.js';
const elk = new ELK();
import { Position } from '@xyflow/react';
import type { CoverageNode, CoverageEdge, CoverageNodeData } from './types/graph';

interface ElkNodeChild {
  id: string;
  width?: number;
  height?: number;
  x?: number;
  y?: number;
}

interface ElkEdgeItem {
  id: string;
  sources: string[];
  targets: string[];
}

interface ElkGraphData {
  id: string;
  layoutOptions: Record<string, string>;
  children: ElkNodeChild[];
  edges: ElkEdgeItem[];
}

// Base dimensions for a single node (matches .custom-node min-width + padding)
const nodeWidth = 280;
const nodeHeight = 120;

// Helper to estimate dynamic node width based on label text length
export const estimateNodeWidth = (node: CoverageNode): number => {
  const name = node.data?.name || '';
  const textLen = name.length;
  // Estimate ~16px per character for Korean/English mixed text + padding
  const calculated = Math.max(280, textLen * 16 + 70);
  return Math.min(520, calculated);
};

// 자식 컴포넌트가 5개 이상인 대규모 부모 컨테이너는 2열 고정 대신 최대 6열까지 적응형 그리드로 배치하여 세로 비대화를 방지합니다.
const getAdaptiveChildCols = (childCount: number): number => {
  if (childCount <= 4) return 2;
  return Math.min(6, Math.ceil(Math.sqrt(childCount * 1.25)));
};

/**
 * 부모 컨테이너 내부 자식 노드들의 상대 그리드 좌표와 부모 박스 크기(width, height)만 동기적으로 산출합니다.
 * 루트 노드의 영속 좌표(layout_x, layout_y)가 이미 모두 존재하는 그래프 로드 시 무거운 ELK 실행을 건너뛰는 Fast-Path에서 재사용됩니다.
 */
export const layoutSubflowChildren = (nodes: CoverageNode[], direction = 'TB') => {
  const isHorizontal = direction === 'LR';
  const targetPos = isHorizontal ? Position.Left : Position.Top;
  const sourcePos = isHorizontal ? Position.Right : Position.Bottom;

  // -- Step 1: Group children by parent --
  const parentToChildren: Record<string, CoverageNode[]> = {};
  nodes.forEach(n => {
    if (n.parentId) {
      if (!parentToChildren[n.parentId]) parentToChildren[n.parentId] = [];
      parentToChildren[n.parentId].push(n);
    }
  });

  // -- Step 2: Lay out children inside each parent and compute parent dimensions --
  const newNodes = nodes.map(n => ({
    ...n,
    targetPosition: targetPos,
    sourcePosition: sourcePos,
    style: n.style ? { ...n.style } : undefined,
  }));
  const newNodeById = new Map<string, CoverageNode>(newNodes.map(n => [n.id, n]));
  const nodeDimensions: Record<string, { w: number; h: number }> = {};

  // Grid layout parameters for children inside a parent
  const CHILD_W = 320;      // Expanded so children comfortably contain longer feature titles
  const CHILD_GAP_X = 140;  // Ample horizontal gap between child nodes for clean edge routing
  const CHILD_GAP_Y = 130;  // Ample vertical gap between rows
  const PAD_LEFT = 50;      // Generous side padding
  const PAD_RIGHT = 50;
  const PAD_BOTTOM = 70;    // Generous bottom padding

  newNodes.forEach(n => {
    if (!n.parentId && parentToChildren[n.id]) {
      // This is a parent node
      const children = parentToChildren[n.id];
      const cols = getAdaptiveChildCols(children.length);
      const numRows = Math.ceil(children.length / cols);
      const numCols = Math.min(children.length, cols);
      
      const nodeData = n.data as CoverageNodeData | undefined;
      const badgesCount = nodeData?.badges?.length || 0;
      // Generous top padding so child nodes never encroach on parent title, type, and tags
      const PAD_TOP = badgesCount > 0 ? 170 + (badgesCount * 36) : 160;

      // Calculate dynamic row heights based on children's badges
      const rowHeights: number[] = Array(numRows).fill(180);
      children.forEach((child, i) => {
        const row = Math.floor(i / cols);
        const childData = child.data as CoverageNodeData | undefined;
        const childBadgesCount = childData?.badges?.length || 0;
        const checklistCount = Array.isArray(childData?.properties?.checklist)
          ? childData!.properties!.checklist!.length
          : 0;
        const isChildModified =
          childData?.is_modified === true ||
          childData?.properties?.is_modified === true ||
          childData?.properties?.is_modified === 'true';
        const aliasesCount = Array.isArray(childData?.aliases) ? childData!.aliases!.length : 0;
        const extraChecklistH = checklistCount > 0 ? 34 : 0;
        const extraModifiedH = isChildModified ? 32 : 0;
        const extraAliasesH = aliasesCount > 2 ? Math.ceil((aliasesCount - 2) / 3) * 24 : 0;
        // 140px base + ~40px per badge
        const childH = 140 + (childBadgesCount * 40) + extraChecklistH + extraModifiedH + extraAliasesH;
        if (childH > rowHeights[row]) {
          rowHeights[row] = childH;
        }
      });

      // Lay out each child in a grid
      children.forEach((child, i) => {
        const row = Math.floor(i / cols);
        const col = i % cols;
        const x = PAD_LEFT + col * (CHILD_W + CHILD_GAP_X);
        
        let y = PAD_TOP;
        for (let r = 0; r < row; r++) {
          y += rowHeights[r] + CHILD_GAP_Y;
        }
        
        const childNode = newNodeById.get(child.id);
        if (childNode) {
          childNode.position = { x, y };
        }
      });

      // Calculate parent dimensions to fully contain all children
      const totalChildrenW = numCols * CHILD_W + (numCols - 1) * CHILD_GAP_X;
      let totalChildrenH = 0;
      for (let r = 0; r < numRows; r++) {
        totalChildrenH += rowHeights[r];
      }
      totalChildrenH += Math.max(0, numRows - 1) * CHILD_GAP_Y;
      
      const parentW = PAD_LEFT + totalChildrenW + PAD_RIGHT;
      const parentH = PAD_TOP + totalChildrenH + PAD_BOTTOM;

      nodeDimensions[n.id] = { w: parentW, h: parentH };

      // Apply Clean Light theme visual styling to the parent node with cloned style
      n.style = {
        ...(n.style || {}),
        width: parentW,
        height: parentH,
        padding: '0px',
        backgroundColor: '#f8fafc',
        border: '1.5px solid #cbd5e1',
        borderRadius: '16px',
        boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.05), 0 2px 4px -2px rgba(0, 0, 0, 0.05)',
      };
    } else if (!n.parentId && !n.hidden) {
      // Regular root node (e.g. TestCase)
      const estimatedW = estimateNodeWidth(n);
      nodeDimensions[n.id] = { w: estimatedW, h: nodeHeight };
    }
  });

  return { newNodes, nodeDimensions };
};

/**
 * Dagre-based layout with parent-child (subflow) support.
 * 
 * Strategy:
 * 1. Identify parent-child relationships (nodes with parentId).
 * 2. Lay out children inside parents using a simple grid.
 * 3. Calculate parent dimensions with generous padding so children never overflow.
 * 4. Feed only root-level nodes into Dagre for global positioning.
 * 5. Apply Dagre positions to root nodes; children keep their relative positions.
 */
export const getLayoutedElements = async (nodes: CoverageNode[], edges: CoverageEdge[], direction = 'TB') => {
  const isHorizontal = direction === 'LR';
  const elkGraph: ElkGraphData = {
    id: "root",
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': isHorizontal ? 'RIGHT' : 'DOWN',
      'elk.spacing.nodeNode': '220',
      'elk.layered.spacing.nodeNodeBetweenLayers': '260',
    },
    children: [],
    edges: []
  };

  const { newNodes, nodeDimensions } = layoutSubflowChildren(nodes, direction);
  const nodeById = new Map<string, CoverageNode>(nodes.map(n => [n.id, n]));
  const registeredRootIds = new Set<string>();

  // -- Step 3: Register only root nodes with ELK --
  newNodes.forEach(node => {
    if (!node.parentId && !node.hidden) {
      const dims = nodeDimensions[node.id] || { w: nodeWidth, h: nodeHeight };
      elkGraph.children.push({ id: node.id, width: dims.w, height: dims.h });
      registeredRootIds.add(node.id);
    }
  });

  // -- Step 4: Register edges with ELK (route through parents if needed) --
  edges.forEach(edge => {
    const sourceNode = nodeById.get(edge.source);
    const targetNode = nodeById.get(edge.target);
    const effectiveSource = sourceNode?.parentId || edge.source;
    const effectiveTarget = targetNode?.parentId || edge.target;
    
    if (effectiveSource !== effectiveTarget && 
        registeredRootIds.has(effectiveSource) && 
        registeredRootIds.has(effectiveTarget)) {
      elkGraph.edges.push({
        id: edge.id,
        sources: [effectiveSource],
        targets: [effectiveTarget]
      });
    }
  });

  const layoutedGraph = await elk.layout(elkGraph as unknown as Parameters<typeof elk.layout>[0]);
  const elkPosMap = new Map<string, { x: number; y: number }>();
  layoutedGraph.children?.forEach(c => {
    if (typeof c.x === 'number' && typeof c.y === 'number') {
      elkPosMap.set(c.id, { x: c.x, y: c.y });
    }
  });

  // -- Step 5: Apply ELK positions to root nodes --
  const finalNodes = newNodes.map(node => {
    const newNode = { ...node };

    if (!newNode.parentId) {
      const elkPos = elkPosMap.get(newNode.id);
      newNode.targetPosition = isHorizontal ? Position.Left : Position.Top;
      newNode.sourcePosition = isHorizontal ? Position.Right : Position.Bottom;

      if (elkPos) {
        newNode.position = {
          x: elkPos.x,
          y: elkPos.y,
        };
      }
    } else {
      // Child nodes: keep relative positions (already set above)
      newNode.targetPosition = isHorizontal ? Position.Left : Position.Top;
      newNode.sourcePosition = isHorizontal ? Position.Right : Position.Bottom;
    }

    return newNode;
  });

  return { nodes: finalNodes, edges };
};

// (Feature Pruning Tier 1, 2026-10) getGridLayoutedElements(Grid Layout) 제거 — ELK 계층형 레이아웃으로 일원화
