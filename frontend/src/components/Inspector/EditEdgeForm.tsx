import React from 'react';
import type { Dispatch, SetStateAction } from 'react';
import type { EditFormData } from '../../types/ui';
import type { CoverageNode, CoverageEdge, StatusName } from '../../types/graph';
import { EDGE_TYPE_OPTIONS, STATUS_ICON } from '../../utils/constants';
import { t } from '../../locales/koKR';

interface EditEdgeFormProps {
  editFormData: EditFormData;
  setEditFormData: Dispatch<SetStateAction<EditFormData>>;
  nodes?: CoverageNode[];
  edges?: CoverageEdge[];
  selectedEdge?: CoverageEdge | null;
  setSelectedEdge?: Dispatch<SetStateAction<CoverageEdge | null>>;
  onFocusNode?: (nodeId: string, openEditTab?: boolean) => void;
  handleReverseEdge?: () => Promise<void>;
  handleUpdateEdgeStatusById?: (edgeId: string, status: StatusName) => Promise<void>;
  handleSaveStatus: (status: StatusName) => Promise<void>;
  handleDelete: () => Promise<void>;
  handleSave: () => Promise<void>;
}

export const EditEdgeForm: React.FC<EditEdgeFormProps> = ({
  editFormData,
  setEditFormData,
  nodes = [],
  edges = [],
  selectedEdge,
  setSelectedEdge,
  onFocusNode,
  handleReverseEdge,
  handleUpdateEdgeStatusById,
  handleSaveStatus,
  handleDelete,
  handleSave,
}) => {
  const underlyingIds = Array.isArray(selectedEdge?.data?.underlyingEdgeIds)
    ? selectedEdge!.data!.underlyingEdgeIds!
    : [];
  const isMergedProxy = underlyingIds.length > 1;
  const underlyingEdges = isMergedProxy
    ? edges.filter(re => underlyingIds.includes(re.id))
    : [];

  const sourceId = selectedEdge?.source || editFormData.source || '';
  const targetId = selectedEdge?.target || editFormData.target || '';
  const sourceNode = sourceId ? nodes.find(n => n.id === sourceId) : undefined;
  const targetNode = targetId ? nodes.find(n => n.id === targetId) : undefined;
  const sourceName = sourceNode?.data?.name || sourceId;
  const targetName = targetNode?.data?.name || targetId;

  return (
    <>
      {(sourceId || targetId) && (
        <div
          data-testid="edge-endpoints-box"
          style={{
            padding: '10px 12px',
            marginBottom: '12px',
            backgroundColor: '#f8fafc',
            border: '1.5px solid #e2e8f0',
            borderRadius: '10px',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
            <span style={{ fontSize: '0.76rem', fontWeight: 700, color: '#475569' }}>
              {t.edgeForm.endpointsTitle}
            </span>
            {!isMergedProxy && handleReverseEdge && (
              <button
                type="button"
                data-testid="reverse-edge-btn"
                title={t.edgeForm.reverseTitle}
                onClick={() => { void handleReverseEdge(); }}
                style={{
                  padding: '3px 8px',
                  fontSize: '0.75rem',
                  fontWeight: 700,
                  color: '#1d4ed8',
                  backgroundColor: '#eff6ff',
                  border: '1px solid #bfdbfe',
                  borderRadius: '6px',
                  cursor: 'pointer',
                }}
              >
                {t.edgeForm.reverseBtn}
              </button>
            )}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
            <button
              type="button"
              data-testid="edge-endpoint-source"
              title={t.edgeForm.jumpToEndpointTitle(sourceName)}
              onClick={() => { if (sourceId && onFocusNode) onFocusNode(sourceId, true); }}
              style={{
                flex: '1 1 100px',
                minWidth: 0,
                padding: '5px 8px',
                fontSize: '0.8rem',
                fontWeight: 600,
                color: '#0f172a',
                backgroundColor: '#ffffff',
                border: '1px solid #cbd5e1',
                borderRadius: '6px',
                cursor: sourceId && onFocusNode ? 'pointer' : 'default',
                textAlign: 'left',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              <span style={{ fontSize: '0.68rem', color: '#2563eb', fontWeight: 700, marginRight: '4px' }}>
                [{t.edgeForm.sourceBadge}]
              </span>
              {sourceName}
            </button>
            <span style={{ fontSize: '0.85rem', fontWeight: 700, color: '#64748b', flexShrink: 0 }}>
              ──▶
            </span>
            <button
              type="button"
              data-testid="edge-endpoint-target"
              title={t.edgeForm.jumpToEndpointTitle(targetName)}
              onClick={() => { if (targetId && onFocusNode) onFocusNode(targetId, true); }}
              style={{
                flex: '1 1 100px',
                minWidth: 0,
                padding: '5px 8px',
                fontSize: '0.8rem',
                fontWeight: 600,
                color: '#0f172a',
                backgroundColor: '#ffffff',
                border: '1px solid #cbd5e1',
                borderRadius: '6px',
                cursor: targetId && onFocusNode ? 'pointer' : 'default',
                textAlign: 'left',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              <span style={{ fontSize: '0.68rem', color: '#ea580c', fontWeight: 700, marginRight: '4px' }}>
                [{t.edgeForm.targetBadge}]
              </span>
              {targetName}
            </button>
          </div>
        </div>
      )}

      {isMergedProxy && underlyingEdges.length > 0 && (
        <div
          data-testid="proxy-underlying-edges-box"
          style={{
            padding: '10px 12px',
            marginBottom: '12px',
            backgroundColor: '#fffbeb',
            border: '1.5px solid #fde68a',
            borderRadius: '10px',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ fontSize: '0.8rem', fontWeight: 700, color: '#92400e' }}>
            {t.edgeForm.proxyNotice(underlyingEdges.length)}
          </div>
          <div style={{ fontSize: '0.73rem', color: '#78350f', lineHeight: 1.4 }}>
            {t.edgeForm.proxyHint}
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', maxHeight: '190px', overflowY: 'auto' }}>
            {underlyingEdges.map(re => {
              const reSrcName = nodes.find(n => n.id === re.source)?.data?.name || re.source;
              const reTgtName = nodes.find(n => n.id === re.target)?.data?.name || re.target;
              const reStatus: StatusName = (re.data?.test_status as StatusName) || 'Untested';
              const reIcon = STATUS_ICON[reStatus] || '⚪';
              return (
                <div
                  key={re.id}
                  data-testid={`proxy-underlying-item-${re.id}`}
                  style={{
                    padding: '6px 8px',
                    backgroundColor: '#ffffff',
                    border: '1px solid #e2e8f0',
                    borderRadius: '8px',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '4px',
                  }}
                >
                  <div style={{ fontSize: '0.78rem', fontWeight: 600, color: '#0f172a', wordBreak: 'keep-all' }}>
                    <span style={{ marginRight: '4px' }}>{reIcon}</span>
                    {reSrcName} ──▶ {reTgtName}
                    {re.data?.action ? ` (${re.data.action})` : ''}
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: '4px' }}>
                    {handleUpdateEdgeStatusById && (
                      <>
                        <button
                          type="button"
                          title={t.inspector.markPassed}
                          onClick={() => { void handleUpdateEdgeStatusById(re.id, 'Passed'); }}
                          style={{ padding: '2px 6px', fontSize: '0.72rem', backgroundColor: '#dcfce7', color: '#166534', border: '1px solid #86efac', borderRadius: '5px', cursor: 'pointer' }}
                        >
                          ✓
                        </button>
                        <button
                          type="button"
                          title={t.inspector.markFailed}
                          onClick={() => { void handleUpdateEdgeStatusById(re.id, 'Failed'); }}
                          style={{ padding: '2px 6px', fontSize: '0.72rem', backgroundColor: '#fee2e2', color: '#991b1b', border: '1px solid #fca5a5', borderRadius: '5px', cursor: 'pointer' }}
                        >
                          ✖
                        </button>
                        <button
                          type="button"
                          title={t.inspector.resetStatus}
                          onClick={() => { void handleUpdateEdgeStatusById(re.id, 'Untested'); }}
                          style={{ padding: '2px 6px', fontSize: '0.72rem', backgroundColor: '#f1f5f9', color: '#475569', border: '1px solid #cbd5e1', borderRadius: '5px', cursor: 'pointer' }}
                        >
                          ↺
                        </button>
                      </>
                    )}
                    {setSelectedEdge && (
                      <button
                        type="button"
                        title={t.edgeForm.proxySelectTitle}
                        onClick={() => {
                          setSelectedEdge(re);
                          setEditFormData({
                            id: re.id,
                            source: re.source,
                            target: re.target,
                            label: (re.label as string) || re.data?.type || 'Transition',
                            name: '',
                            aliases: [],
                            description: '',
                            test_status: re.data?.test_status || 'Untested',
                            edgeType: re.data?.type || (re.label as string) || 'Transition',
                            action: re.data?.action || '',
                            properties: { ...(re.data?.properties || {}) },
                            type: 'edge',
                          });
                        }}
                        style={{ padding: '2px 8px', fontSize: '0.72rem', fontWeight: 600, backgroundColor: '#eff6ff', color: '#1d4ed8', border: '1px solid #bfdbfe', borderRadius: '5px', cursor: 'pointer' }}
                      >
                        {t.edgeForm.proxySelectBtn}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      <div className="form-group">
        <label htmlFor="edgeType" className="form-label">
          {t.inspector.edgeType}
          <span className="info-icon-wrapper" data-tooltip-id="app-tooltip" data-tooltip-content={t.tooltip.edgeType}>?</span>
        </label>
        {/* data.type도 함께 갱신해야 전파 엔진(edgeTypeOf)이 바뀐 타입(예: Return 전환)을 인식합니다. */}
        <select
          id="edgeType"
          value={editFormData.edgeType || 'Transition'}
          onChange={e => setEditFormData({ ...editFormData, edgeType: e.target.value })}
        >
          {EDGE_TYPE_OPTIONS.map(et => (
            <option key={et} value={et}>{t.edgeType[et] || et}</option>
          ))}
          {editFormData.edgeType && !(EDGE_TYPE_OPTIONS as readonly string[]).includes(editFormData.edgeType) && (
            <option value={editFormData.edgeType}>{editFormData.edgeType}</option>
          )}
        </select>
      </div>
      <div className="form-group">
        <label htmlFor="edgeAction" className="form-label">
          {t.inspector.actionTrigger}
          <span className="info-icon-wrapper" data-tooltip-id="app-tooltip" data-tooltip-content={t.tooltip.actionTrigger}>?</span>
        </label>
        <input
          id="edgeAction"
          type="text"
          value={editFormData.action || ''}
          onChange={e => setEditFormData({ ...editFormData, action: e.target.value })}
          placeholder={t.inspector.actionPlaceholder}
        />
      </div>

      <div className="form-group">
        <label className="form-label">
          {t.inspector.status}
          <span className="info-icon-wrapper" data-tooltip-id="app-tooltip" data-tooltip-content={t.tooltip.status}>?</span>
        </label>
        <div style={{ display: 'flex', gap: '8px', marginTop: '5px', flexWrap: 'wrap' }}>
          <button className="success" onClick={(e) => { e.preventDefault(); handleSaveStatus('Passed'); }}>
            {t.inspector.markPassed}
          </button>
          <button className="danger" onClick={(e) => { e.preventDefault(); handleSaveStatus('Failed'); }}>
            {t.inspector.markFailed}
          </button>
          <button
            onClick={(e) => { e.preventDefault(); handleSaveStatus('Untested'); }}
            style={{ border: '1.5px solid #cbd5e1', backgroundColor: '#f8fafc', color: '#334155' }}
          >
            {t.inspector.resetStatus}
          </button>
        </div>
      </div>

      <div style={{ display: 'flex', gap: '8px', marginTop: '16px' }}>
        <button className="danger" style={{ flex: 1 }} onClick={handleDelete}>
          {t.common.delete}
        </button>
        <button className="primary" style={{ flex: 1 }} onClick={handleSave}>
          {t.common.save}
        </button>
      </div>
    </>
  );
};
