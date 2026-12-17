import React, { useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  ShieldAlert,
  XCircle,
} from 'lucide-react';
import type { Trace } from '../types';

export const ToolTracesBar: React.FC<{ traces: Trace[] }> = ({ traces }) => {
  const [expanded, setExpanded] = useState(false);

  if (!traces || traces.length === 0) return null;

  const totalMs = traces.reduce(
    (sum, t) => sum + (typeof t.elapsed_ms === 'number' ? t.elapsed_ms : 0),
    0,
  );
  const hasBlocked = traces.some((t) => t.status === 'blocked');
  const hasError = traces.some((t) => t.status === 'error');

  return (
    <div className="trace-box">
      <button
        type="button"
        className={`trace-toggle ${hasBlocked ? 'is-blocked' : ''} ${hasError ? 'is-error' : ''}`}
        onClick={() => setExpanded((v) => !v)}
      >
        <Cpu size={13} className="trace-icon" />
        <span>
          已调用 <strong>{traces.length}</strong> 个确定性工具
          {totalMs > 0 ? ` · 耗时 ${Math.round(totalMs)}ms` : ''}
          {hasBlocked ? ' · 含锁单/权限拦截保护' : ''}
        </span>
        <span className="trace-hint">
          {expanded ? '收起' : '点开查看'}
          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
      </button>

      {expanded && (
        <div className="trace-list">
          {traces.map((trace, idx) => (
            <div key={`${trace.tool}-${idx}`} className="trace-item">
              <span className={`trace-status status-${trace.status}`}>
                {trace.status === 'ok' && <CheckCircle2 size={13} />}
                {trace.status === 'blocked' && <ShieldAlert size={13} />}
                {trace.status === 'error' && <XCircle size={13} />}
              </span>
              <span className="trace-label">{trace.label || trace.tool}</span>
              <code className="trace-tool">{trace.tool}</code>
              <span className={`trace-pill status-${trace.status}`}>
                {trace.status === 'ok'
                  ? '成功'
                  : trace.status === 'blocked'
                    ? '已拦截保护'
                    : '异常'}
              </span>
              {typeof trace.elapsed_ms === 'number' && (
                <span className="trace-ms">{Math.round(trace.elapsed_ms)}ms</span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
