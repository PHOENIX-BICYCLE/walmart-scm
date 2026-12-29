import React, { useState } from 'react';
import {
  ChevronDown,
  FileSpreadsheet,
  MessageSquare,
  PanelLeftClose,
  Plus,
  Settings,
  Shield,
  Sparkles,
} from 'lucide-react';
import { ROLE_MAP, ROLES } from '../types';
import type { HealthStatus, Role, Session } from '../types';

interface SidebarProps {
  collapsed: boolean;
  role: Role;
  sessions: Session[];
  activeSessionId: string;
  health: HealthStatus | null;
  healthOnline: boolean;
  lanAuthLocked?: boolean;
  onToggleCollapse: () => void;
  onRoleChange: (role: Role) => void;
  onLogoutLanRole?: () => void;
  onNewChat: () => void;
  onSelectSession: (sessionId: string) => void;
  onOpenSettings: () => void;
}

function formatSessionTime(iso: string): string {
  if (!iso) return '';
  const normalized = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?$/.test(iso)
    ? `${iso.replace(' ', 'T')}Z`
    : iso;
  const d = new Date(normalized);
  if (Number.isNaN(d.getTime())) {
    return iso.slice(5, 16).replace('T', ' ');
  }
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  if (sameDay) return `${hh}:${mm}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`;
}

export const Sidebar: React.FC<SidebarProps> = ({
  collapsed,
  role,
  sessions,
  activeSessionId,
  health,
  healthOnline,
  lanAuthLocked = false,
  onToggleCollapse,
  onRoleChange,
  onLogoutLanRole,
  onNewChat,
  onSelectSession,
  onOpenSettings,
}) => {
  const [roleMenuOpen, setRoleMenuOpen] = useState(false);
  const currentRole = ROLE_MAP[role];

  if (collapsed) return null;

  const healthTooltip = healthOnline
    ? `O-Agent 在线 · ${
        health?.db ? `${health.db.batches} 批次 / ${health.db.snapshots} 快照` : '引擎就绪'
      }`
    : '后端连接中或未启动（默认端口 8098）';

  return (
    <aside className="sidebar" id="o-agent-sidebar" aria-label="侧边导航栏">
      {/* Brand + live backend status */}
      <div className="sidebar-brand">
        <div className="brand-left">
          <div className="brand-logo" aria-hidden="true">
            <Sparkles size={16} />
          </div>
          <div className="brand-text">
            <div className="brand-title">凤凰国际 · O-Agent</div>
            <div className="brand-sub" title={healthTooltip}>
              <span
                className={`status-dot ${healthOnline ? 'online' : 'offline'}`}
              />
              <span>沃尔玛订单对话智能体</span>
            </div>
          </div>
        </div>
        <button
          type="button"
          id="btn-collapse-sidebar"
          className="icon-btn"
          title="收起左侧边栏"
          onClick={onToggleCollapse}
        >
          <PanelLeftClose size={16} />
        </button>
      </div>

      {/* Role identity / switcher */}
      <div className="role-switcher-wrap">
        <div className="sidebar-section-label">
          {lanAuthLocked ? '已绑定岗位身份（内网权限锁定）' : '当前岗位身份（严格按角色隔离权限）'}
        </div>
        {lanAuthLocked ? (
          <div className="role-trigger is-locked" id="locked-role-card">
            <span
              className="role-avatar"
              style={{ backgroundColor: currentRole.accent }}
            >
              {currentRole.avatar}
            </span>
            <div className="role-trigger-info">
              <div className="role-trigger-name">
                <strong>{currentRole.name}</strong>
              </div>
              <div className="role-trigger-tag">
                <Shield size={11} />
                <span>{currentRole.tag}</span>
              </div>
            </div>
            {onLogoutLanRole && (
              <button
                type="button"
                id="btn-logout-lan-role"
                className="lan-logout-btn"
                onClick={onLogoutLanRole}
                title="退出当前岗位口令，切换其他授权岗位"
              >
                退出
              </button>
            )}
          </div>
        ) : (
          <>
            <button
              type="button"
              id="btn-role-switcher"
              className={`role-trigger ${roleMenuOpen ? 'is-open' : ''}`}
              onClick={() => setRoleMenuOpen((v) => !v)}
            >
              <span
                className="role-avatar"
                style={{ backgroundColor: currentRole.accent }}
              >
                {currentRole.avatar}
              </span>
              <div className="role-trigger-info">
                <div className="role-trigger-name">
                  <strong>{currentRole.name}</strong>
                </div>
                <div className="role-trigger-tag">
                  <Shield size={11} />
                  <span>{currentRole.tag}</span>
                </div>
              </div>
              <ChevronDown
                size={15}
                className={`role-chevron ${roleMenuOpen ? 'is-rotated' : ''}`}
              />
            </button>

            {roleMenuOpen && (
              <div className="role-dropdown" role="listbox" aria-label="切换角色">
                {ROLES.map((item) => {
                  const active = item.role === role;
                  return (
                    <button
                      key={item.role}
                      type="button"
                      id={`role-opt-${item.role}`}
                      role="option"
                      aria-selected={active}
                      className={`role-option ${active ? 'is-active' : ''}`}
                      onClick={() => {
                        setRoleMenuOpen(false);
                        if (item.role !== role) {
                          onRoleChange(item.role);
                        }
                      }}
                    >
                      <span
                        className="role-avatar small"
                        style={{ backgroundColor: item.accent }}
                      >
                        {item.avatar}
                      </span>
                      <div className="role-option-text">
                        <div className="role-option-top">
                          <strong>{item.name}</strong>
                        </div>
                        <div className="role-option-desc">{item.tag}</div>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </>
        )}

        {/* Zero-learning-cost Role Duty & Permission Card */}
        <div className="role-duty-card">
          <div className="role-duty-row">
            <FileSpreadsheet size={13} className="role-duty-icon" />
            <div>
              <span className="role-duty-k">可发文件：</span>
              <span>{currentRole.formsToDrop}</span>
            </div>
          </div>
          <div className="role-duty-row">
            <Shield size={13} className="role-duty-icon" />
            <div>
              <span className="role-duty-k">权限边界：</span>
              <span>{currentRole.guardHint}</span>
            </div>
          </div>
        </div>
      </div>

      {/* New Chat Button */}
      <div className="sidebar-actions">
        <button
          type="button"
          id="btn-new-chat"
          className="new-chat-btn"
          onClick={onNewChat}
        >
          <Plus size={16} />
          <span>新建对话</span>
        </button>
      </div>

      {/* History sessions */}
      <div className="sidebar-sessions">
        <div className="sidebar-section-label">
          对话记录（{currentRole.name}）
        </div>
        {sessions.length === 0 ? (
          <div className="sessions-empty">暂无历史对话，直接发一句话或拖入表格即可开始</div>
        ) : (
          <div className="sessions-list">
            {sessions.map((s) => {
              const active = s.session_id === activeSessionId;
              return (
                <button
                  key={s.session_id}
                  type="button"
                  className={`session-item ${active ? 'is-active' : ''}`}
                  onClick={() => onSelectSession(s.session_id)}
                  title={s.title}
                >
                  <MessageSquare size={14} className="session-icon" />
                  <div className="session-meta">
                    <span className="session-title">
                      {s.title || '未命名对话'}
                    </span>
                    <span className="session-time">
                      {formatSessionTime(s.updated_at)}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Minimal single settings link */}
      <div className="sidebar-footer sidebar-footer-single">
        <button
          type="button"
          id="btn-llm-settings"
          className="footer-btn"
          onClick={onOpenSettings}
          title="配置本地零配置内核或外部大模型 API"
        >
          <Settings size={14} />
          <span>大模型连接设置</span>
        </button>
      </div>
    </aside>
  );
};
