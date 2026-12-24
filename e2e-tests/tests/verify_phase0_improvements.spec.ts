import { test, expect, APIRequestContext } from '../fixtures';

type SeedIds = { tc1: string; root: string; child: string; settings: string };

const getSeedIds = async (request: APIRequestContext): Promise<SeedIds> => {
  const graph = await (await request.get('/api/graph')).json();
  const byKey = (key: string) => {
    const n = graph.nodes.find((x: any) =>
      x.properties?.id === key ||
      x.id === key ||
      x.name === key ||
      (key === 'Game_Root' && (x.name === 'Game Testing Root' || x.aliases?.includes('Root'))) ||
      (key === 'Game_Child' && (x.name === 'Game Testing Child' || x.aliases?.includes('Sub'))) ||
      (key === 'Game_Settings' && (x.name === 'Game Settings' || x.aliases?.includes('Settings'))) ||
      (key === 'TC1' && (x.label === 'TestCase' || x.name === 'Initial TC' || x.properties?.title === 'Initial TC'))
    );
    if (!n) throw new Error(`seed node ${key} not found in graph`);
    return n.id as string;
  };
  return {
    tc1: byKey('TC1'),
    root: byKey('Game_Root'),
    child: byKey('Game_Child'),
    settings: byKey('Game_Settings'),
  };
};

test.describe('Phase 0 Improvements Verification (Track 1 ~ Track 2)', () => {
  let ids: SeedIds;

  test.beforeEach(async ({ page, request }) => {
    const resetRes = await request.post('/api/dev/reset-seed', { timeout: 30000 });
    expect(resetRes.ok()).toBeTruthy();
    ids = await getSeedIds(request);
    await page.addInitScript(() => {
      window.localStorage.setItem('savedShowAll', 'true');
    });
  });

  test.afterAll(async ({ request }) => {
    await request.delete('/api/presets/e2e_temp_custom_preset').catch(() => {});
    await request.post('/api/dev/reset-seed');
  });

  test('1. Contains hierarchy invariants (Single Parent & Max Depth = 1) enforced in API and UI', async ({ page, request }) => {
    // ParentA --Contains--> Child1
    const parentARes = await request.post('/api/nodes', {
      data: { label: 'Screen', name: 'Parent_Screen_A', test_status: 'Untested', properties: {} },
    });
    const parentAId = await parentARes.json();
    const parentBRes = await request.post('/api/nodes', {
      data: { label: 'Screen', name: 'Parent_Screen_B', test_status: 'Untested', properties: {} },
    });
    const parentBId = await parentBRes.json();
    const child1Res = await request.post('/api/nodes', {
      data: { label: 'Component', name: 'Child_Button_1', test_status: 'Untested', properties: {} },
    });
    const child1Id = await child1Res.json();
    const grandChildRes = await request.post('/api/nodes', {
      data: { label: 'Component', name: 'GrandChild_Icon', test_status: 'Untested', properties: {} },
    });
    const grandChildId = await grandChildRes.json();

    const okContains = await request.post('/api/edges', {
      data: { source: parentAId, target: child1Id, type: 'Contains', test_status: 'Untested', properties: {} },
    });
    expect(okContains.ok()).toBeTruthy();

    // Single Parent violation: ParentB --Contains--> Child1 -> HTTP 400
    const dupParentRes = await request.post('/api/edges', {
      data: { source: parentBId, target: child1Id, type: 'Contains', test_status: 'Untested', properties: {} },
    });
    expect(dupParentRes.status()).toBe(400);

    // Max Depth = 1 violation: Child1 --Contains--> GrandChild -> HTTP 400
    const depthChildRes = await request.post('/api/edges', {
      data: { source: child1Id, target: grandChildId, type: 'Contains', test_status: 'Untested', properties: {} },
    });
    expect(depthChildRes.status()).toBe(400);

    // UI verification: create ParentB --Transition--> Child1, attempt to update type to Contains in EditEdgeForm
    const transRes = await request.post('/api/edges', {
      data: { source: parentBId, target: child1Id, type: 'Transition', test_status: 'Untested', properties: {} },
    });
    expect(transRes.ok()).toBeTruthy();
    const transEdgeId = await transRes.json();

    const graphLoaded = page.waitForResponse(res => res.url().includes('/api/graph') && res.status() === 200);
    await page.goto('/');
    await graphLoaded;

    await page.getByRole('button', { name: 'Edit' }).click();
    const edgeLocator = page.locator(`.react-flow__edge[data-id="${transEdgeId}"]`);
    await expect(edgeLocator).toBeVisible();
    await edgeLocator.locator('path').first().dispatchEvent('click');

    const edgeTypeSelect = page.locator('#edgeType');
    await expect(edgeTypeSelect).toBeVisible();
    await edgeTypeSelect.selectOption('Contains');

    await page.locator('.details-panel button.primary:has-text("Save")').click();

    await expect(page.locator('.error-toast')).toBeVisible();
    const graphAfter = await (await request.get('/api/graph')).json();
    const edgeInDb = graphAfter.edges.find((e: any) => e.id === transEdgeId);
    expect(edgeInDb.type).toBe('Transition');
  });

  test('2. Collapsed parent merged Proxy Edge displays underlying edges and propagates status to real edges', async ({ page, request }) => {
    const p1 = await (await request.post('/api/nodes', {
      data: { label: 'Screen', name: 'Lobby_Group', test_status: 'Untested', properties: {} },
    })).json();
    const p2 = await (await request.post('/api/nodes', {
      data: { label: 'Screen', name: 'Shop_Group', test_status: 'Untested', properties: {} },
    })).json();
    const c1 = await (await request.post('/api/nodes', {
      data: { label: 'Component', name: 'Lobby_Btn_A', test_status: 'Untested', properties: {} },
    })).json();
    const c2 = await (await request.post('/api/nodes', {
      data: { label: 'Component', name: 'Lobby_Btn_B', test_status: 'Untested', properties: {} },
    })).json();
    const t1 = await (await request.post('/api/nodes', {
      data: { label: 'Popup', name: 'Shop_Tab_A', test_status: 'Untested', properties: {} },
    })).json();
    const t2 = await (await request.post('/api/nodes', {
      data: { label: 'Popup', name: 'Shop_Tab_B', test_status: 'Untested', properties: {} },
    })).json();

    await request.post('/api/edges', { data: { source: p1, target: c1, type: 'Contains', test_status: 'Untested', properties: {} } });
    await request.post('/api/edges', { data: { source: p1, target: c2, type: 'Contains', test_status: 'Untested', properties: {} } });
    await request.post('/api/edges', { data: { source: p2, target: t1, type: 'Contains', test_status: 'Untested', properties: {} } });
    await request.post('/api/edges', { data: { source: p2, target: t2, type: 'Contains', test_status: 'Untested', properties: {} } });

    const realEdge1 = await (await request.post('/api/edges', {
      data: { source: c1, target: t1, type: 'Transition', action: 'Click Tab A', test_status: 'Untested', properties: {} },
    })).json();
    const realEdge2 = await (await request.post('/api/edges', {
      data: { source: c2, target: t2, type: 'Transition', action: 'Click Tab B', test_status: 'Untested', properties: {} },
    })).json();

    const graphLoaded = page.waitForResponse(res => res.url().includes('/api/graph') && res.status() === 200);
    await page.goto('/');
    await graphLoaded;

    // Collapse all parents via top toolbar button
    const collapseAllBtn = page.locator('.toolbar-collapse-all-btn');
    await expect(collapseAllBtn).toBeVisible();
    await collapseAllBtn.click();

    // Verify collapsed state persisted to backend
    await expect.poll(async () => {
      const g = await (await request.get('/api/graph')).json();
      const pNode = g.nodes.find((n: any) => n.id === p1);
      return pNode?.properties?.is_collapsed;
    }).toBe(true);

    // Select the merged proxy edge between Lobby_Group and Shop_Group
    await page.getByRole('button', { name: 'Edit' }).click();
    const proxyEdge = page.locator(`.react-flow__edge[data-id="${p1}-${p2}-Transition"]`);
    await expect(proxyEdge).toBeVisible();
    await proxyEdge.locator('path').first().dispatchEvent('click');

    // Verify merged underlying edges list is rendered in EditEdgeForm
    const proxyBox = page.getByTestId('proxy-underlying-edges-box');
    await expect(proxyBox).toBeVisible();
    await expect(page.getByTestId(`proxy-underlying-item-${realEdge1}`)).toBeVisible();
    await expect(page.getByTestId(`proxy-underlying-item-${realEdge2}`)).toBeVisible();

    // Mark Passed on the merged Proxy Edge -> updates both underlying real edges in Neo4j
    await page.locator('.details-panel button.success').click();

    await expect.poll(async () => {
      const g = await (await request.get('/api/graph')).json();
      const e1 = g.edges.find((e: any) => e.id === realEdge1);
      const e2 = g.edges.find((e: any) => e.id === realEdge2);
      return `${e1?.test_status}:${e2?.test_status}`;
    }).toBe('Passed:Passed');
  });

  test('3. Manual layout coordinates persist across reload and clear on Re-layout', async ({ page, request }) => {
    // Save explicit coordinates for Game_Settings via batch position API
    const posRes = await request.post('/api/nodes/positions', {
      data: { positions: [{ id: ids.settings, x: 640, y: 410 }] },
    });
    expect(posRes.ok()).toBeTruthy();

    const graphLoaded = page.waitForResponse(res => res.url().includes('/api/graph') && res.status() === 200);
    await page.goto('/');
    await graphLoaded;

    const settingsNode = page.locator(`.react-flow__node[data-id="${ids.settings}"]`);
    await expect(settingsNode).toBeVisible();
    await expect.poll(async () => {
      return await settingsNode.evaluate((el) => (el as HTMLElement).style.transform);
    }).toContain('translate(640px, 410px)');

    // Reload page and confirm manual coordinates remain intact
    const reloadGraph = page.waitForResponse(res => res.url().includes('/api/graph') && res.status() === 200);
    await page.reload();
    await reloadGraph;
    await expect.poll(async () => {
      return await settingsNode.evaluate((el) => (el as HTMLElement).style.transform);
    }).toContain('translate(640px, 410px)');

    // Click Re-layout (with no node selected) -> resets saved layout_x / layout_y in backend
    await page.locator('button:has-text("Re-layout")').click();
    await expect.poll(async () => {
      const g = await (await request.get('/api/graph')).json();
      const st = g.nodes.find((n: any) => n.id === ids.settings);
      return st?.properties?.layout_x ?? null;
    }).toBeNull();
  });

  test('4. Edge direction reversal (⇄) supports Ctrl+Z Undo and Ctrl+Y Redo', async ({ page, request }) => {
    const edgeId = await (await request.post('/api/edges', {
      data: {
        source: ids.root,
        target: ids.settings,
        type: 'Transition',
        action: 'Open Settings',
        test_status: 'Passed',
        properties: {},
      },
    })).json();

    const graphLoaded = page.waitForResponse(res => res.url().includes('/api/graph') && res.status() === 200);
    await page.goto('/');
    await graphLoaded;

    await page.getByRole('button', { name: 'Edit' }).click();
    const edgeLocator = page.locator(`.react-flow__edge[data-id="${edgeId}"]`);
    await expect(edgeLocator).toBeVisible();
    await edgeLocator.locator('path').first().dispatchEvent('click');

    await expect(page.getByTestId('edge-endpoints-box')).toBeVisible();
    const reverseBtn = page.getByTestId('reverse-edge-btn');
    await expect(reverseBtn).toBeVisible();

    // Reverse direction: root -> settings becomes settings -> root
    await reverseBtn.click();
    await expect.poll(async () => {
      const g = await (await request.get('/api/graph')).json();
      const matched = g.edges.find((e: any) => e.action === 'Open Settings');
      return matched ? `${matched.source}->${matched.target}:${matched.test_status}` : '';
    }).toBe(`${ids.settings}->${ids.root}:Passed`);
    await expect(edgeLocator).toHaveCount(0);

    // Ensure focus is not inside an input before pressing Ctrl+Z / Ctrl+Y
    await page.locator('.react-flow__pane').focus().catch(() => {});
    await page.keyboard.press('Control+z');

    await expect.poll(async () => {
      const g = await (await request.get('/api/graph')).json();
      const matched = g.edges.find((e: any) => e.action === 'Open Settings');
      return matched ? `${matched.source}->${matched.target}:${matched.test_status}` : '';
    }).toBe(`${ids.root}->${ids.settings}:Passed`);

    // Redo with Ctrl+Y -> re-applies settings -> root
    await page.keyboard.press('Control+y');
    await expect.poll(async () => {
      const g = await (await request.get('/api/graph')).json();
      const matched = g.edges.find((e: any) => e.action === 'Open Settings');
      return matched ? `${matched.source}->${matched.target}:${matched.test_status}` : '';
    }).toBe(`${ids.settings}->${ids.root}:Passed`);
  });

  test('5. Custom preset lifecycle (protected guard + delete) and one-click QA summary report copy', async ({ page, context, request }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    const customId = 'e2e_temp_custom_preset';

    try {
      // Built-in sample preset deletion must be rejected with HTTP 403
      const protectedDel = await request.delete('/api/presets/minimal_e2e');
      expect(protectedDel.status()).toBe(403);

      // Create a custom preset via API
      const saveRes = await request.post('/api/presets', {
        data: { id: customId, name: 'E2E Temporary Preset', description: 'Lifecycle test preset' },
      });
      expect(saveRes.ok()).toBeTruthy();

      const graphLoaded = page.waitForResponse(res => res.url().includes('/api/graph') && res.status() === 200);
      await page.goto('/');
      await graphLoaded;

      // Test QA Markdown summary copy button on ViewTab
      const copyBtn = page.getByTestId('copy-qa-report-btn');
      await expect(copyBtn).toBeVisible();
      await copyBtn.click();
      await expect(copyBtn).toContainText('복사됨');
      const clipboardText = await page.evaluate(() => navigator.clipboard.readText());
      expect(clipboardText).toContain('CoverageMap QA 요약 리포트');

      // Open Preset Manager Modal
      await page.locator('.toolbar-btn-presets').click();
      await expect(page.getByTestId('preset-export-minimal_e2e')).toBeVisible();
      // Protected sample must NOT expose overwrite or delete buttons
      await expect(page.getByTestId('preset-delete-minimal_e2e')).toHaveCount(0);
      await expect(page.getByTestId('preset-overwrite-minimal_e2e')).toHaveCount(0);

      // Custom preset MUST expose export, overwrite, and delete buttons
      await expect(page.getByTestId(`preset-export-${customId}`)).toBeVisible();
      await expect(page.getByTestId(`preset-overwrite-${customId}`)).toBeVisible();
      const deleteBtn = page.getByTestId(`preset-delete-${customId}`);
      await expect(deleteBtn).toBeVisible();

      page.once('dialog', dialog => dialog.accept());
      await deleteBtn.click();

      await expect(page.getByTestId(`preset-delete-${customId}`)).toHaveCount(0);
      const getDeleted = await request.get(`/api/presets/${customId}`);
      expect(getDeleted.status()).toBe(404);
    } finally {
      await request.delete(`/api/presets/${customId}`).catch(() => {});
    }
  });
});
