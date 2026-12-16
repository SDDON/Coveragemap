import type { CoverageNode, CoverageEdge } from '../types/graph';
import { edgeTypeOf } from '../statusPropagation';
import { computeDomainScope, isContainsEdge } from './graphScopes';

export interface CompactLayoutOptions {
  /** 격리 모드(isDomainIsolated) 활성화 시 외부 연결 허브(.domain-hub)도 배치에서 제외하여 더욱 밀착 배치합니다. */
  excludeHubs?: boolean;
}

export interface CompactLayoutResult {
  positionsByNodeId: Map<string, { x: number; y: number }>;
}

interface RootBox {
  id: string;
  name: string;
  w: number;
  h: number;
}

interface ClusterBlock {
  nodeIds: string[];
  width: number;
  height: number;
  offsets: Map<string, { dx: number; dy: number }>;
  sortName: string;
}

const DEFAULT_ROOT_W = 280;
const DEFAULT_ROOT_H = 128;

// 클러스터 내부 및 다열 그리드 간격 상수 (간선 라벨 가독성 및 0px 카드 겹침 보장)
const INTRA_CLUSTER_GAP_X = 168;
const INTRA_CLUSTER_GAP_Y = 84;
const MAX_CLUSTER_LAYER_COLS = 5;
const CLUSTER_BLOCK_GAP_X = 144;
const CLUSTER_BLOCK_GAP_Y = 104;
const GRID_GAP_X = 76;
const GRID_GAP_Y = 68;
const SECTION_GAP_Y = 116;

function isGlobalNode(node?: CoverageNode | null): boolean {
  if (!node) return false;
  const val = node.data?.properties?.is_global ?? node.data?.is_global;
  return val === true || val === 'true' || String(val ?? '').toLowerCase() === 'true';
}

function estimateRootBox(node: CoverageNode): RootBox {
  const isExpandedGroup = Boolean(node.data?.hasChildren && !node.data?.isCollapsed);
  const name = String(node.data?.name || node.id);
  const textEstimatedW = Math.min(520, Math.max(DEFAULT_ROOT_W, name.length * 16 + 70));

  const styleW = typeof node.style?.width === 'number' ? node.style.width : Number(node.style?.width);
  const styleH = typeof node.style?.height === 'number' ? node.style.height : Number(node.style?.height);

  // 접힌 부모 노드는 style.width=280, measured.height(또는 기본 높이)를 사용하고,
  // 펼쳐진 부모 컨테이너는 자식 그리드를 감싸는 styleW/styleH 또는 measured 크기를 그대로 존중합니다.
  const w =
    (Number.isFinite(node.measured?.width) && (node.measured!.width as number) > 0
      ? (node.measured!.width as number)
      : 0) ||
    (Number.isFinite(styleW) && styleW > 0 ? styleW : 0) ||
    (Number.isFinite(node.width) && (node.width as number) > 0 ? (node.width as number) : 0) ||
    (isExpandedGroup ? 520 : textEstimatedW);

  const badgesCount = Array.isArray(node.data?.badges) ? node.data.badges.length : 0;
  const fallbackLeafH = DEFAULT_ROOT_H + badgesCount * 34;

  const h =
    (Number.isFinite(node.measured?.height) && (node.measured!.height as number) > 0
      ? (node.measured!.height as number)
      : 0) ||
    (Number.isFinite(styleH) && styleH > 0 ? styleH : 0) ||
    (Number.isFinite(node.height) && (node.height as number) > 0 ? (node.height as number) : 0) ||
    (isExpandedGroup ? 340 : fallbackLeafH);

  return { id: node.id, name, w, h };
}

function compareNaturalName(a: { name: string; id: string }, b: { name: string; id: string }): number {
  const byName = a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });
  return byName !== 0 ? byName : a.id.localeCompare(b.id);
}

/**
 * 다열 그리드 배치 헬퍼:
 * 각 열의 최대 너비와 각 행의 최대 높이를 동적으로 계산하여,
 * 펼쳐진 부모 컨테이너와 일반 카드가 섞여 있어도 단 1px의 겹침도 발생하지 않도록 배치합니다.
 */
function layoutBoxesInGrid(
  boxes: RootBox[],
  maxCols: number,
  gapX: number,
  gapY: number
): { width: number; height: number; offsets: Map<string, { dx: number; dy: number }> } {
  const offsets = new Map<string, { dx: number; dy: number }>();
  if (boxes.length === 0) {
    return { width: 0, height: 0, offsets };
  }

  const cols = Math.max(1, Math.min(maxCols, boxes.length));
  const rows = Math.ceil(boxes.length / cols);
  const colWidths = new Array<number>(cols).fill(0);
  const rowHeights = new Array<number>(rows).fill(0);

  boxes.forEach((box, idx) => {
    const r = Math.floor(idx / cols);
    const c = idx % cols;
    if (box.w > colWidths[c]) colWidths[c] = box.w;
    if (box.h > rowHeights[r]) rowHeights[r] = box.h;
  });

  const colStartX = new Array<number>(cols).fill(0);
  for (let c = 1; c < cols; c++) {
    colStartX[c] = colStartX[c - 1] + colWidths[c - 1] + gapX;
  }

  const rowStartY = new Array<number>(rows).fill(0);
  for (let r = 1; r < rows; r++) {
    rowStartY[r] = rowStartY[r - 1] + rowHeights[r - 1] + gapY;
  }

  boxes.forEach((box, idx) => {
    const r = Math.floor(idx / cols);
    const c = idx % cols;
    // 열 내부에서 카드 가로 중앙 정렬하지 않고 좌측 기준 정렬해 다열 카드 라인을 깔끔하게 맞춥니다.
    offsets.set(box.id, { dx: colStartX[c], dy: rowStartY[r] });
  });

  const totalW = colStartX[cols - 1] + colWidths[cols - 1];
  const totalH = rowStartY[rows - 1] + rowHeights[rows - 1];
  return { width: totalW, height: totalH, offsets };
}

/**
 * 연결된 도메인 내부 미니 클러스터(예: A1 ➔ A15, A3 ➔ A8 ➔ A22) 레이아웃:
 * 1) 클러스터 내부 방향성 간선으로 위상 계층(Topological Layers)을 추출합니다 (사이클이 있어도 안전하게 분해).
 * 2) 각 계층의 최대 분기가 1~2개이고 전체 노드가 5개 이하인 선형/소형 체인(예: A1 ➔ A15)은
 *    좌➔우 인접 배치하여 두 노드가 바로 옆 칸에서 짧은 직결 화살표로 이어지게 합니다.
 * 3) 분기가 큰 서브 클러스터는 위➔아래 계층 + 계층당 최대 5열 줄바꿈으로 배치합니다.
 */
function layoutConnectedCluster(
  memberIds: string[],
  boxById: Map<string, RootBox>,
  directedOut: Map<string, Set<string>>,
  directedIn: Map<string, Set<string>>
): ClusterBlock {
  const memberSet = new Set(memberIds);
  const inDeg = new Map<string, number>();
  const outDeg = new Map<string, number>();

  for (const id of memberIds) {
    let inC = 0;
    let outC = 0;
    directedIn.get(id)?.forEach(src => {
      if (memberSet.has(src)) inC += 1;
    });
    directedOut.get(id)?.forEach(tgt => {
      if (memberSet.has(tgt)) outC += 1;
    });
    inDeg.set(id, inC);
    outDeg.set(id, outC);
  }

  // 사이클 안전 위상 계층 배정 (Kahn + Cycle Fallback)
  const remaining = new Set(memberIds);
  const layers: RootBox[][] = [];

  while (remaining.size > 0) {
    let frontier = Array.from(remaining).filter(id => (inDeg.get(id) || 0) === 0);
    if (frontier.length === 0) {
      // 순환 간선이 있는 경우 진출 차수가 높고 진입 차수가 낮은 노드를 시드로 선택하여 무한 루프 방지
      frontier = [
        Array.from(remaining).sort((a, b) => {
          const diff = (outDeg.get(b) || 0) - (inDeg.get(b) || 0) - ((outDeg.get(a) || 0) - (inDeg.get(a) || 0));
          if (diff !== 0) return diff;
          return compareNaturalName(boxById.get(a)!, boxById.get(b)!);
        })[0],
      ];
    } else {
      frontier.sort((a, b) => compareNaturalName(boxById.get(a)!, boxById.get(b)!));
    }

    layers.push(frontier.map(id => boxById.get(id)!));
    for (const id of frontier) {
      remaining.delete(id);
    }
    for (const id of frontier) {
      directedOut.get(id)?.forEach(tgt => {
        if (remaining.has(tgt)) {
          inDeg.set(tgt, Math.max(0, (inDeg.get(tgt) || 0) - 1));
        }
      });
    }
  }

  const maxLayerSize = Math.max(...layers.map(l => l.length));
  const useHorizontalChain = memberIds.length <= 5 && layers.length >= 2 && maxLayerSize <= 2;
  const offsets = new Map<string, { dx: number; dy: number }>();

  const firstSorted = [...memberIds]
    .map(id => boxById.get(id)!)
    .sort(compareNaturalName)[0];

  if (useHorizontalChain) {
    // 좌 ➔ 우 미니 체인 배치 (예: [A1] ──▶ [A15] 바로 옆 인접 배치)
    const colWidths: number[] = [];
    const colHeights: number[] = [];
    layers.forEach(layer => {
      colWidths.push(Math.max(...layer.map(b => b.w)));
      const totalH = layer.reduce((acc, b) => acc + b.h, 0) + Math.max(0, layer.length - 1) * INTRA_CLUSTER_GAP_Y;
      colHeights.push(totalH);
    });

    const clusterH = Math.max(...colHeights);
    let currX = 0;
    layers.forEach((layer, lIdx) => {
      const colH = colHeights[lIdx];
      let currY = Math.round((clusterH - colH) / 2);
      layer.forEach(box => {
        offsets.set(box.id, { dx: currX, dy: currY });
        currY += box.h + INTRA_CLUSTER_GAP_Y;
      });
      currX += colWidths[lIdx] + INTRA_CLUSTER_GAP_X;
    });

    const clusterW = Math.max(0, currX - INTRA_CLUSTER_GAP_X);
    return {
      nodeIds: memberIds,
      width: clusterW,
      height: clusterH,
      offsets,
      sortName: firstSorted?.name || memberIds[0],
    };
  }

  // 분기가 큰 연관 클러스터: 위 ➔ 아래 계층 + 계층별 다열 그리드 줄바꿈
  const layerBlocks = layers.map(layer =>
    layoutBoxesInGrid(layer, MAX_CLUSTER_LAYER_COLS, INTRA_CLUSTER_GAP_X, INTRA_CLUSTER_GAP_Y)
  );
  const clusterW = Math.max(...layerBlocks.map(lb => lb.width));
  let currY = 0;
  layerBlocks.forEach(lb => {
    const shiftX = Math.round((clusterW - lb.width) / 2);
    lb.offsets.forEach((pos, nodeId) => {
      offsets.set(nodeId, { dx: pos.dx + shiftX, dy: currY + pos.dy });
    });
    currY += lb.height + INTRA_CLUSTER_GAP_Y + 20;
  });

  const clusterH = Math.max(0, currY - (INTRA_CLUSTER_GAP_Y + 20));
  return {
    nodeIds: memberIds,
    width: clusterW,
    height: clusterH,
    offsets,
    sortName: firstSorted?.name || memberIds[0],
  };
}

/**
 * 도메인 필터 활성화 시 원본 DB 좌표를 건드리지 않고,
 * 1) 도메인 내부 연관 노드 묶음(예: A1 ➔ A15)은 인접 미니 플로우 클러스터로 우선 배치하고
 * 2) 독립 단일 도메인 노드들(예: 공통 허브에만 물린 30개 팬아웃 노드)은 16:9 적응형 다열 그리드로 줄바꿈하며
 * 3) 연결된 외부 허브 노드를 상/하단 중앙에 정렬하는 임시 뷰 좌표를 산출합니다.
 */
export function computeDomainCompactPositions(
  selectedDomain: string,
  nodes: CoverageNode[],
  edges: CoverageEdge[],
  options: CompactLayoutOptions = {}
): CompactLayoutResult {
  const positionsByNodeId = new Map<string, { x: number; y: number }>();
  if (!selectedDomain || nodes.length === 0) {
    return { positionsByNodeId };
  }

  const nodeById = new Map<string, CoverageNode>();
  nodes.forEach(n => nodeById.set(n.id, n));

  const toVisibleRoot = (nodeId: string): CoverageNode | null => {
    let curr = nodeById.get(nodeId);
    const visited = new Set<string>();
    while (curr?.parentId && !visited.has(curr.id)) {
      visited.add(curr.id);
      curr = nodeById.get(curr.parentId);
    }
    if (!curr || curr.hidden || isGlobalNode(curr)) return null;
    return curr;
  };

  const scope = computeDomainScope(selectedDomain, nodes, edges);

  const domainRootSet = new Set<string>();
  scope.matchedNodeIds.forEach(id => {
    const root = toVisibleRoot(id);
    if (root) domainRootSet.add(root.id);
  });

  const hubRootSet = new Set<string>();
  if (!options.excludeHubs) {
    scope.hubNodeIds.forEach(id => {
      const root = toVisibleRoot(id);
      if (root && !domainRootSet.has(root.id)) {
        hubRootSet.add(root.id);
      }
    });
  }

  if (domainRootSet.size === 0 && hubRootSet.size === 0) {
    return { positionsByNodeId };
  }

  const boxById = new Map<string, RootBox>();
  domainRootSet.forEach(id => {
    const nd = nodeById.get(id);
    if (nd) boxById.set(id, estimateRootBox(nd));
  });
  hubRootSet.forEach(id => {
    const nd = nodeById.get(id);
    if (nd) boxById.set(id, estimateRootBox(nd));
  });

  // 도메인 내부 루트 간 연결 그래프 및 외부 허브 진입/진출 방향 집계
  const directedOut = new Map<string, Set<string>>();
  const directedIn = new Map<string, Set<string>>();
  const undirected = new Map<string, Set<string>>();
  const hubOutToDomainCount = new Map<string, number>();
  const hubInFromDomainCount = new Map<string, number>();

  domainRootSet.forEach(id => {
    directedOut.set(id, new Set());
    directedIn.set(id, new Set());
    undirected.set(id, new Set());
  });

  for (const e of edges) {
    if (isContainsEdge(e)) continue;
    const srcNode = nodeById.get(e.source);
    const tgtNode = nodeById.get(e.target);
    if (!srcNode || !tgtNode || isGlobalNode(srcNode) || isGlobalNode(tgtNode)) continue;

    const srcRoot = toVisibleRoot(e.source);
    const tgtRoot = toVisibleRoot(e.target);
    if (!srcRoot || !tgtRoot || srcRoot.id === tgtRoot.id) continue;

    const isReturn = edgeTypeOf(e) === 'RETURN';
    const sInDomain = domainRootSet.has(srcRoot.id);
    const tInDomain = domainRootSet.has(tgtRoot.id);

    if (sInDomain && tInDomain) {
      // Return 간선이더라도 두 노드가 상호 연관되어 있음은 동일하므로 무방향 클러스터링에는 포함하되,
      // 위상 방향(선후행) 계산에서는 Return을 역전시키지 않습니다.
      undirected.get(srcRoot.id)!.add(tgtRoot.id);
      undirected.get(tgtRoot.id)!.add(srcRoot.id);
      if (!isReturn) {
        directedOut.get(srcRoot.id)!.add(tgtRoot.id);
        directedIn.get(tgtRoot.id)!.add(srcRoot.id);
      }
    } else if (!isReturn && hubRootSet.has(srcRoot.id) && tInDomain) {
      hubOutToDomainCount.set(srcRoot.id, (hubOutToDomainCount.get(srcRoot.id) || 0) + 1);
    } else if (!isReturn && sInDomain && hubRootSet.has(tgtRoot.id)) {
      hubInFromDomainCount.set(tgtRoot.id, (hubInFromDomainCount.get(tgtRoot.id) || 0) + 1);
    }
  }

  // 연결 성분 분해: 크기 >= 2 연관 클러스터 vs 크기 == 1 독립 단일 노드
  const visited = new Set<string>();
  const connectedClusters: ClusterBlock[] = [];
  const standaloneBoxes: RootBox[] = [];

  const sortedDomainIds = Array.from(domainRootSet).sort((a, b) =>
    compareNaturalName(boxById.get(a)!, boxById.get(b)!)
  );

  for (const startId of sortedDomainIds) {
    if (visited.has(startId)) continue;
    const comp: string[] = [];
    const queue = [startId];
    visited.add(startId);
    while (queue.length > 0) {
      const curr = queue.shift()!;
      comp.push(curr);
      const neighbors = Array.from(undirected.get(curr) || []).sort((a, b) =>
        compareNaturalName(boxById.get(a)!, boxById.get(b)!)
      );
      for (const nxt of neighbors) {
        if (!visited.has(nxt)) {
          visited.add(nxt);
          queue.push(nxt);
        }
      }
    }

    if (comp.length >= 2) {
      connectedClusters.push(layoutConnectedCluster(comp, boxById, directedOut, directedIn));
    } else {
      standaloneBoxes.push(boxById.get(startId)!);
    }
  }

  // 연관 클러스터는 크기 내림차순 -> 이름 자연순으로 안정 정렬 (상태 마킹 시 위치 점프 방지)
  connectedClusters.sort((a, b) => {
    if (b.nodeIds.length !== a.nodeIds.length) return b.nodeIds.length - a.nodeIds.length;
    return a.sortName.localeCompare(b.sortName, undefined, { numeric: true, sensitivity: 'base' });
  });
  standaloneBoxes.sort(compareNaturalName);

  // 외부 허브를 상단 진입 허브(Entry Hubs)와 하단 후속 허브(Exit Hubs)로 분류
  const entryHubBoxes: RootBox[] = [];
  const exitHubBoxes: RootBox[] = [];
  Array.from(hubRootSet)
    .map(id => boxById.get(id)!)
    .sort(compareNaturalName)
    .forEach(box => {
      const outC = hubOutToDomainCount.get(box.id) || 0;
      const inC = hubInFromDomainCount.get(box.id) || 0;
      if (outC === 0 && inC > 0) {
        exitHubBoxes.push(box);
      } else {
        entryHubBoxes.push(box);
      }
    });

  // 16:9 유효 캔버스 비율에 맞춘 독립 단일 노드 다열 그리드 열 수 산출 (예: 30개 -> 6열 × 5행)
  const standaloneCount = standaloneBoxes.length;
  const standaloneCols =
    standaloneCount <= 3
      ? Math.max(1, standaloneCount)
      : standaloneCount <= 8
        ? Math.min(4, Math.ceil(Math.sqrt(standaloneCount * 1.35)))
        : Math.min(6, Math.max(4, Math.ceil(Math.sqrt(standaloneCount * 1.4))));

  const standaloneGrid = layoutBoxesInGrid(standaloneBoxes, standaloneCols, GRID_GAP_X, GRID_GAP_Y);

  // 연관 클러스터 Shelf Bin-Packing 목표 가로폭 산출
  const maxClusterW = connectedClusters.reduce((m, c) => Math.max(m, c.width), 0);
  const targetShelfWidth = Math.max(1680, standaloneGrid.width, maxClusterW);

  const clusterShelves: Array<{ clusters: ClusterBlock[]; width: number; height: number }> = [];
  if (connectedClusters.length > 0) {
    let currShelf: ClusterBlock[] = [];
    let currW = 0;
    let currH = 0;

    for (const cl of connectedClusters) {
      const nextW = currShelf.length === 0 ? cl.width : currW + CLUSTER_BLOCK_GAP_X + cl.width;
      if (currShelf.length > 0 && nextW > targetShelfWidth) {
        clusterShelves.push({ clusters: currShelf, width: currW, height: currH });
        currShelf = [cl];
        currW = cl.width;
        currH = cl.height;
      } else {
        currShelf.push(cl);
        currW = nextW;
        currH = Math.max(currH, cl.height);
      }
    }
    if (currShelf.length > 0) {
      clusterShelves.push({ clusters: currShelf, width: currW, height: currH });
    }
  }

  const entryHubGrid = layoutBoxesInGrid(entryHubBoxes, 5, GRID_GAP_X, GRID_GAP_Y);
  const exitHubGrid = layoutBoxesInGrid(exitHubBoxes, 5, GRID_GAP_X, GRID_GAP_Y);

  const maxClustersShelfW = clusterShelves.reduce((m, s) => Math.max(m, s.width), 0);
  const overallWidth = Math.max(
    entryHubGrid.width,
    maxClustersShelfW,
    standaloneGrid.width,
    exitHubGrid.width,
    DEFAULT_ROOT_W
  );

  let cursorY = 0;

  // Zone 0: 상단 진입/공통 허브 (가운데 정렬)
  if (entryHubBoxes.length > 0) {
    const startX = Math.round((overallWidth - entryHubGrid.width) / 2);
    entryHubGrid.offsets.forEach((off, nodeId) => {
      positionsByNodeId.set(nodeId, { x: startX + off.dx, y: cursorY + off.dy });
    });
    cursorY += entryHubGrid.height + SECTION_GAP_Y;
  }

  // Zone 1: 도메인 내부 연관 미니 플로우 클러스터 (예: [A1 ──▶ A15])
  if (clusterShelves.length > 0) {
    for (let sIdx = 0; sIdx < clusterShelves.length; sIdx++) {
      const shelf = clusterShelves[sIdx];
      let shelfX = Math.round((overallWidth - shelf.width) / 2);
      for (const cl of shelf.clusters) {
        const verticalAlignOffset = Math.round((shelf.height - cl.height) / 2);
        cl.offsets.forEach((off, nodeId) => {
          positionsByNodeId.set(nodeId, {
            x: shelfX + off.dx,
            y: cursorY + verticalAlignOffset + off.dy,
          });
        });
        shelfX += cl.width + CLUSTER_BLOCK_GAP_X;
      }
      cursorY += shelf.height + (sIdx < clusterShelves.length - 1 ? CLUSTER_BLOCK_GAP_Y : SECTION_GAP_Y);
    }
  }

  // Zone 2: 독립 단일 도메인 노드 다열 그리드 (예: 6열 × 5행)
  if (standaloneBoxes.length > 0) {
    const startX = Math.round((overallWidth - standaloneGrid.width) / 2);
    standaloneGrid.offsets.forEach((off, nodeId) => {
      positionsByNodeId.set(nodeId, { x: startX + off.dx, y: cursorY + off.dy });
    });
    cursorY += standaloneGrid.height + SECTION_GAP_Y;
  }

  // Zone 3: 하단 후속 진출 허브 (가운데 정렬)
  if (exitHubBoxes.length > 0) {
    const startX = Math.round((overallWidth - exitHubGrid.width) / 2);
    exitHubGrid.offsets.forEach((off, nodeId) => {
      positionsByNodeId.set(nodeId, { x: startX + off.dx, y: cursorY + off.dy });
    });
  }

  return { positionsByNodeId };
}
