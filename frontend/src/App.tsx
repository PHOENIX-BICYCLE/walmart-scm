import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Bell,
  FileSpreadsheet,
  KeyRound,
  Loader2,
  MessageSquareText,
  PanelLeftOpen,
  Paperclip,
  RefreshCw,
  Send,
  ShieldCheck,
  Sparkles,
  Upload,
} from 'lucide-react';
import {
  ApiError,
  clearStoredLanAuth,
  downloadWithRole,
  getAuthStatus,
  getBriefing,
  getHealth,
  getSessionDetail,
  getSessions,
  getStoredLanAuth,
  sendAction,
  sendChat,
  setStoredLanAuth,
  uploadFile,
  verifyLanRole,
} from './api';
import { DecisionCardView } from './components/DecisionCardView';
import { LlmConfigModal } from './components/LlmConfigModal';
import { MarkdownLite } from './components/MarkdownLite';
import { Sidebar } from './components/Sidebar';
import {
  formatAgentDisplayName,
  formatBatchStatus,
  ROLE_MAP,
  ROLES,
} from './types';
import type {
  Action,
  HealthStatus,
  Message,
  Obj,
  Reply,
  Role,
  Session,
} from './types';

type ToastItem = {
  id: number;
  tone: 'info' | 'success' | 'error';
  text: string;
};

function resolveInitialRole(): Role {
  try {
    const params = new URLSearchParams(window.location.search);
    const qRole = (params.get('role') || '').trim() as Role;
    if (qRole && qRole in ROLE_MAP) {
      return qRole;
    }
  } catch {
    // ignore URL parse failure
  }
  const stored = getStoredLanAuth();
  if (stored && stored.role in ROLE_MAP) {
    return stored.role;
  }
  return 'ops_tang';
}

function getAgentBadgeClass(tag: string): string {
  if (tag.includes('Agent 1') || tag.includes('机密预测')) return 'tag-agent1';
  if (tag.includes('双Agent') || tag.includes('协同')) return 'tag-dual';
  return 'tag-agent2';
}

function getDirectDownloadUrl(payload: Obj): string | null {
  if (typeof payload.download_url === 'string' && payload.download_url.trim()) {
    return payload.download_url.trim();
  }
  if (
    typeof payload.url === 'string' &&
    payload.url.trim().startsWith('/api/core/export')
  ) {
    return payload.url.trim();
  }
  return null;
}

function findDownloadUrlInReply(reply: Reply): string | null {
  for (const card of reply.cards || []) {
    for (const act of card.actions || []) {
      const url = getDirectDownloadUrl(act.payload || {});
      if (url) return url;
    }
  }
  return null;
}

export const App: React.FC = () => {
  const [role, setRole] = useState<Role>(() => resolveInitialRole());
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);

  // LAN multi-user per-role auth state
  const [authChecking, setAuthChecking] = useState(true);
  const [lanAuthEnabled, setLanAuthEnabled] = useState(false);
  const [lanAuthenticated, setLanAuthenticated] = useState(true);
  const [loginRole, setLoginRole] = useState<Role>(() => resolveInitialRole());
  const [loginCode, setLoginCode] = useState('');
  const [loginError, setLoginError] = useState<string | null>(null);
  const [verifyingLogin, setVerifyingLogin] = useState(false);

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [healthOnline, setHealthOnline] = useState(false);

  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string>('');
  const [activeTitle, setActiveTitle] = useState<string>('O-Agent · 今日订单工作台');

  const [briefing, setBriefing] = useState<Reply | null>(null);
  const [loadingBriefing, setLoadingBriefing] = useState(false);
  const [briefingError, setBriefingError] = useState<string | null>(null);

  const [messages, setMessages] = useState<Message[]>([]);
  const [loadingSession, setLoadingSession] = useState(false);
  const [sending, setSending] = useState(false);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);

  const [inputText, setInputText] = useState('');
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [isDragging, setIsDragging] = useState(false);

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const roleGenRef = useRef(0);
  const dragCounterRef = useRef(0);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const streamEndRef = useRef<HTMLDivElement | null>(null);
  const toastIdRef = useRef(1);

  const pushToast = useCallback(
    (text: string, tone: 'info' | 'success' | 'error' = 'info') => {
      const id = toastIdRef.current++;
      setToasts((prev) => [...prev, { id, text, tone }]);
      window.setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
      }, 4000);
    },
    [],
  );

  // Initial LAN auth check on mount
  useEffect(() => {
    let alive = true;
    const initRole = resolveInitialRole();
    getAuthStatus(initRole)
      .then((res) => {
        if (!alive) return;
        setLanAuthEnabled(Boolean(res.lan_auth));
        if (res.lan_auth) {
          if (res.authenticated && res.role && res.role in ROLE_MAP) {
            setRole(res.role);
            setLanAuthenticated(true);
          } else {
            setLoginRole(initRole);
            setLanAuthenticated(false);
          }
        } else {
          setLanAuthenticated(true);
        }
      })
      .catch(() => {
        if (!alive) return;
        setLanAuthEnabled(false);
        setLanAuthenticated(true);
      })
      .finally(() => {
        if (alive) setAuthChecking(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  // Health check polling
  useEffect(() => {
    let alive = true;
    const poll = () => {
      getHealth()
        .then((h) => {
          if (!alive) return;
          setHealth(h);
          setHealthOnline(h.status === 'ok');
        })
        .catch(() => {
          if (!alive) return;
          setHealthOnline(false);
        });
    };
    poll();
    const timer = window.setInterval(poll, 15000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, []);

  // Auto scroll when messages change
  useEffect(() => {
    if (messages.length > 0 || sending) {
      streamEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }
  }, [messages, sending]);

  // Auto-resize textarea
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 150)}px`;
  }, [inputText]);

  const handleUnauthorizedIfNeeded = useCallback(
    (err: unknown): boolean => {
      if (lanAuthEnabled && err instanceof ApiError && err.status === 401) {
        clearStoredLanAuth();
        setLoginRole(role);
        setLoginCode('');
        setLoginError('岗位口令已失效或未授权，请重新输入当前岗位口令');
        setLanAuthenticated(false);
        return true;
      }
      return false;
    },
    [lanAuthEnabled, role],
  );

  const refreshSessionsList = useCallback(
    async (targetRole: Role, gen: number) => {
      try {
        const res = await getSessions(targetRole);
        if (roleGenRef.current !== gen) return;
        setSessions(Array.isArray(res.sessions) ? res.sessions : []);
      } catch (err) {
        handleUnauthorizedIfNeeded(err);
      }
    },
    [handleUnauthorizedIfNeeded],
  );

  const loadBriefingForRole = useCallback(
    async (targetRole: Role, gen: number) => {
      setLoadingBriefing(true);
      setBriefingError(null);
      try {
        const rep = await getBriefing(targetRole);
        if (roleGenRef.current !== gen) return;
        setBriefing(rep);
      } catch (err) {
        if (roleGenRef.current !== gen) return;
        if (handleUnauthorizedIfNeeded(err)) return;
        const msg =
          err instanceof ApiError
            ? err.message
            : '暂时无法连接 O-Agent 智能体服务，请确认服务端 8098 端口已启动。';
        setBriefingError(msg);
        setBriefing(null);
      } finally {
        if (roleGenRef.current === gen) {
          setLoadingBriefing(false);
        }
      }
    },
    [handleUnauthorizedIfNeeded],
  );

  // Load briefing & sessions once authenticated or whenever role changes
  useEffect(() => {
    if (authChecking || (lanAuthEnabled && !lanAuthenticated)) return;
    const gen = ++roleGenRef.current;
    setActiveSessionId('');
    setActiveTitle('O-Agent · 今日订单工作台');
    setMessages([]);
    setSessions([]);
    setInputText('');
    setBusyActionId(null);
    setSending(false);

    void loadBriefingForRole(role, gen);
    void refreshSessionsList(role, gen);
  }, [
    role,
    authChecking,
    lanAuthEnabled,
    lanAuthenticated,
    loadBriefingForRole,
    refreshSessionsList,
  ]);

  const handleLanLoginSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = loginCode.trim().toUpperCase();
    if (!trimmed) {
      setLoginError('请输入管理员分发的 6 位岗位口令');
      return;
    }
    setVerifyingLogin(true);
    setLoginError(null);
    try {
      await verifyLanRole(loginRole, trimmed);
      setStoredLanAuth(loginRole, trimmed);
      setRole(loginRole);
      setLanAuthenticated(true);
      setLoginCode('');
      pushToast(`已验证并绑定「${ROLE_MAP[loginRole].name}」岗位权限`, 'success');
    } catch (err) {
      setLoginError(
        err instanceof ApiError
          ? err.message
          : '口令验证失败，请确认内网连接正常',
      );
    } finally {
      setVerifyingLogin(false);
    }
  };

  const handleLogoutLanRole = () => {
    clearStoredLanAuth();
    setLoginRole(role);
    setLoginCode('');
    setLoginError(null);
    setLanAuthenticated(false);
  };

  const handleRoleChange = (nextRole: Role) => {
    if (lanAuthEnabled) return;
    if (nextRole === role) return;
    setRole(nextRole);
    pushToast(`已切换至「${ROLE_MAP[nextRole].shortLabel}」权限视角`, 'info');
  };

  const handleNewChat = () => {
    const gen = roleGenRef.current;
    setActiveSessionId('');
    setActiveTitle('O-Agent · 今日订单工作台');
    setMessages([]);
    setInputText('');
    void loadBriefingForRole(role, gen);
  };

  const handleSelectSession = async (sessionId: string) => {
    const gen = roleGenRef.current;
    setLoadingSession(true);
    try {
      const data = await getSessionDetail(role, sessionId);
      if (roleGenRef.current !== gen) return;
      setActiveSessionId(data.session.session_id);
      setActiveTitle(data.session.title || '历史对话');
      const loadedMsgs = Array.isArray(data.messages) ? data.messages : [];
      setMessages(loadedMsgs);
    } catch (err) {
      if (handleUnauthorizedIfNeeded(err)) return;
      pushToast(
        err instanceof Error ? err.message : '加载历史对话失败',
        'error',
      );
    } finally {
      if (roleGenRef.current === gen) {
        setLoadingSession(false);
      }
    }
  };

  const handleSendMessage = async (textOverride?: string) => {
    if (sending) return;
    if (!textOverride && pendingFile) {
      const f = pendingFile;
      const note = inputText.trim();
      setPendingFile(null);
      setInputText('');
      await handleUploadFile(f, note);
      return;
    }
    const text = (textOverride ?? inputText).trim();
    if (!text) return;

    const gen = roleGenRef.current;
    const nowIso = new Date().toISOString();

    if (!textOverride) {
      setInputText('');
    }
    if (messages.length === 0) {
      setActiveTitle(text.length > 26 ? `${text.slice(0, 26)}…` : text);
    }

    setMessages((prev) => [
      ...prev,
      { role: 'user', content: text, created_at: nowIso },
    ]);
    setSending(true);

    try {
      const reply = await sendChat(role, activeSessionId, text);
      if (roleGenRef.current !== gen) return;
      setActiveSessionId(reply.session_id);
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: reply.assistant_message,
          created_at: new Date().toISOString(),
          reply,
        },
      ]);
      void refreshSessionsList(role, gen);
    } catch (err) {
      if (roleGenRef.current !== gen) return;
      if (handleUnauthorizedIfNeeded(err)) return;
      const errMsg =
        err instanceof Error ? err.message : '发送消息失败，请稍后重试';
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: errMsg,
          created_at: new Date().toISOString(),
          reply: {
            session_id: activeSessionId,
            assistant_message: errMsg,
            agent_tag: 'Agent 2 执行风控',
            tool_traces: [],
            cards: [
              {
                card_type: 'error',
                title: '请求未能完成',
                summary: errMsg,
                badges: ['提示'],
                metrics: [],
                options: [],
                actions: [],
              },
            ],
            suggested_prompts: [],
          },
        },
      ]);
    } finally {
      if (roleGenRef.current === gen) {
        setSending(false);
      }
    }
  };

  // Used exclusively for downloading generated spreadsheet attachments (.xlsx / .csv)
  const handleDownloadAttachment = async (action: Action, resolvedPayload: Obj) => {
    if (busyActionId || sending) return;

    const directUrl = getDirectDownloadUrl(resolvedPayload);
    if (directUrl) {
      setBusyActionId(action.action_id);
      try {
        const method =
          resolvedPayload.method === 'POST' ? 'POST' : 'GET';
        const filename = await downloadWithRole(role, directUrl, {
          method,
          body:
            method === 'POST' && resolvedPayload.body
              ? (resolvedPayload.body as Obj)
              : undefined,
        });
        pushToast(`已开始下载表单：${filename}`, 'success');
      } catch (err) {
        if (handleUnauthorizedIfNeeded(err)) return;
        pushToast(
          err instanceof Error ? err.message : '文件下载失败',
          'error',
        );
      } finally {
        setBusyActionId(null);
      }
      return;
    }

    const gen = roleGenRef.current;
    setBusyActionId(action.action_id);
    try {
      const reply = await sendAction(
        role,
        activeSessionId,
        action.endpoint_action,
        resolvedPayload,
      );
      if (roleGenRef.current !== gen) return;
      setActiveSessionId(reply.session_id);
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: reply.assistant_message,
          created_at: new Date().toISOString(),
          reply,
        },
      ]);
      void refreshSessionsList(role, gen);
      const returnedUrl = findDownloadUrlInReply(reply);
      if (returnedUrl) {
        const filename = await downloadWithRole(role, returnedUrl);
        pushToast(`已生成并下载：${filename}`, 'success');
      }
    } catch (err) {
      if (roleGenRef.current !== gen) return;
      if (handleUnauthorizedIfNeeded(err)) return;
      pushToast(
        err instanceof Error ? err.message : '导出文件失败，请稍后重试',
        'error',
      );
    } finally {
      if (roleGenRef.current === gen) {
        setBusyActionId(null);
      }
    }
  };

  const stageFile = (file: File) => {
    if (sending) return;
    const lower = file.name.toLowerCase();
    if (
      !lower.endsWith('.xlsx') &&
      !lower.endsWith('.xls') &&
      !lower.endsWith('.csv')
    ) {
      pushToast('仅支持发送 Excel / CSV 表单（.xlsx / .xls / .csv）', 'error');
      return;
    }
    setPendingFile(file);
    window.setTimeout(() => textareaRef.current?.focus(), 20);
  };

  const handleUploadFile = async (file: File, noteOverride?: string) => {
    if (sending) return;
    const lower = file.name.toLowerCase();
    if (
      !lower.endsWith('.xlsx') &&
      !lower.endsWith('.xls') &&
      !lower.endsWith('.csv')
    ) {
      pushToast('仅支持发送 Excel / CSV 表单（.xlsx / .xls / .csv）', 'error');
      return;
    }

    const gen = roleGenRef.current;
    const nowIso = new Date().toISOString();
    const note = (noteOverride ?? inputText).trim();
    if (noteOverride === undefined && note) {
      setInputText('');
    }

    if (messages.length === 0) {
      setActiveTitle(`发送表单 · ${file.name}`);
    }

    setMessages((prev) => [
      ...prev,
      {
        role: 'user',
        content: note || '已发送业务表单，请按我的岗位职责自动识别并处理',
        uploaded_file: file.name,
        created_at: nowIso,
      },
    ]);
    setSending(true);

    try {
      const reply = await uploadFile(
        role,
        activeSessionId,
        file,
        undefined,
        note || undefined,
      );
      if (roleGenRef.current !== gen) return;
      setActiveSessionId(reply.session_id);
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: reply.assistant_message,
          created_at: new Date().toISOString(),
          reply,
        },
      ]);
      void refreshSessionsList(role, gen);
    } catch (err) {
      if (roleGenRef.current !== gen) return;
      if (handleUnauthorizedIfNeeded(err)) return;
      const errMsg =
        err instanceof Error ? err.message : '表单解析失败，请重试';
      pushToast(errMsg, 'error');
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: errMsg,
          created_at: new Date().toISOString(),
          reply: {
            session_id: activeSessionId,
            assistant_message: errMsg,
            agent_tag: 'Agent 2 执行风控',
            tool_traces: [],
            cards: [
              {
                card_type: 'error',
                title: '表单识别受阻',
                summary: errMsg,
                badges: [err instanceof ApiError ? `HTTP ${err.status}` : '上传提示'],
                metrics: [],
                options: [],
                actions: [],
              },
            ],
            suggested_prompts: [],
          },
        },
      ]);
    } finally {
      if (roleGenRef.current === gen) {
        setSending(false);
      }
    }
  };

  // Drag & drop handlers across the whole conversation canvas
  const handleDragEnter = (e: React.DragEvent) => {
    e.preventDefault();
    dragCounterRef.current += 1;
    if (e.dataTransfer.types.includes('Files')) {
      setIsDragging(true);
    }
  };

  const handleDragLeave = (e: React.DragEvent) => {
    e.preventDefault();
    dragCounterRef.current -= 1;
    if (dragCounterRef.current <= 0) {
      dragCounterRef.current = 0;
      setIsDragging(false);
    }
  };

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    dragCounterRef.current = 0;
    setIsDragging(false);
    const dropped = e.dataTransfer.files?.[0];
    if (dropped) {
      stageFile(dropped);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleSendMessage();
    }
  };

  if (authChecking) {
    return (
      <div className="lan-gate-screen">
        <div className="center-loading">
          <Loader2 size={22} className="spin" />
          <span>正在连接凤凰国际 O-Agent…</span>
        </div>
      </div>
    );
  }

  // LAN Multi-User Role Login Gate (strictly isolates colleagues by role key)
  if (lanAuthEnabled && !lanAuthenticated) {
    const selectedMeta = ROLE_MAP[loginRole];
    return (
      <div className="lan-gate-screen" id="lan-role-login-gate">
        <form className="lan-gate-card" onSubmit={handleLanLoginSubmit}>
          <div className="lan-gate-brand">
            <div className="brand-logo">
              <Sparkles size={18} />
            </div>
            <div>
              <h2>凤凰国际 · O-Agent 沃尔玛订单智能体</h2>
              <p>内网多岗位协同入口 · 输入岗位专属口令后直接与 O-Agent 对话办单</p>
            </div>
          </div>

          <div className="lan-role-grid" role="radiogroup" aria-label="选择你的岗位">
            {ROLES.map((item) => {
              const active = item.role === loginRole;
              return (
                <button
                  key={item.role}
                  type="button"
                  id={`gate-role-${item.role}`}
                  className={`lan-role-tile ${active ? 'is-selected' : ''}`}
                  onClick={() => {
                    setLoginRole(item.role);
                    setLoginError(null);
                  }}
                >
                  <span
                    className="role-avatar small"
                    style={{ backgroundColor: item.accent }}
                  >
                    {item.avatar}
                  </span>
                  <div className="lan-role-tile-info">
                    <strong>{item.name}</strong>
                    <span>{item.tag}</span>
                  </div>
                </button>
              );
            })}
          </div>

          <div className="lan-selected-hint">
            <ShieldCheck size={15} />
            <div>
              <strong>{selectedMeta.name}权限范围：</strong>
              <span>{selectedMeta.guardHint}</span>
            </div>
          </div>

          <label className="field-group" htmlFor="lan-role-key-input">
            <span className="lan-key-label">
              <KeyRound size={14} /> 请输入「{selectedMeta.name}」6 位专属岗位口令
            </span>
            <input
              id="lan-role-key-input"
              type="password"
              autoComplete="off"
              value={loginCode}
              onChange={(e) => setLoginCode(e.target.value)}
              placeholder="输入 6 位岗位口令（演示默认 123456，浏览器自动记住）"
              autoFocus
            />
          </label>

          {loginError && <div className="modal-notice danger">{loginError}</div>}

          <button
            type="submit"
            id="btn-lan-login-submit"
            className="btn-primary lan-submit-btn"
            disabled={verifyingLogin}
          >
            {verifyingLogin ? (
              <>
                <Loader2 size={15} className="spin" /> 正在核验岗位口令…
              </>
            ) : (
              <>进入「{selectedMeta.name}」O-Agent 对话工作台</>
            )}
          </button>
        </form>
      </div>
    );
  }

  const currentRoleMeta = ROLE_MAP[role];

  return (
    <div className="app-shell">
      {/* Left Sidebar: Role Identity + Conversation History */}
      <Sidebar
        collapsed={sidebarCollapsed}
        role={role}
        sessions={sessions}
        activeSessionId={activeSessionId}
        health={health}
        healthOnline={healthOnline}
        lanAuthLocked={lanAuthEnabled}
        onToggleCollapse={() => setSidebarCollapsed((v) => !v)}
        onRoleChange={handleRoleChange}
        onLogoutLanRole={handleLogoutLanRole}
        onNewChat={handleNewChat}
        onSelectSession={handleSelectSession}
        onOpenSettings={() => setSettingsOpen(true)}
      />

      {/* Center Pure Conversational Workspace */}
      <main
        id="o-agent-chat-main"
        className={`chat-main ${isDragging ? 'is-dragging' : ''}`}
        onDragEnter={handleDragEnter}
        onDragLeave={handleDragLeave}
        onDragOver={handleDragOver}
        onDrop={handleDrop}
      >
        {/* Minimalist Header (zero toolbar button clutter) */}
        <header className="chat-header">
          <div className="chat-header-left">
            {sidebarCollapsed && (
              <button
                type="button"
                id="btn-expand-sidebar"
                className="icon-btn"
                title="展开左侧边栏"
                onClick={() => setSidebarCollapsed(false)}
              >
                <PanelLeftOpen size={17} />
              </button>
            )}
            <h1 className="chat-title">{activeTitle}</h1>
            <span
              className="header-role-pill"
              style={{
                color: currentRoleMeta.accent,
                borderColor: `${currentRoleMeta.accent}33`,
                backgroundColor: `${currentRoleMeta.accent}12`,
              }}
            >
              当前身份：{currentRoleMeta.shortLabel}
            </span>
          </div>

          <div className="chat-header-right">
            <span className="feishu-target-pill">
              发表单 + 对话即办 · 最终输出一张 PO LIST 对接飞书看板
            </span>
          </div>
        </header>

        {/* Full-screen File Drag Overlay */}
        {isDragging && (
          <div className="drop-overlay">
            <div className="drop-overlay-card">
              <Upload size={34} />
              <strong>松开鼠标，把表单直接发给 O-Agent</strong>
              <span>
                自动识别客户 Line Level 订单表、修订表（Revision Log）、工厂算柜返表或
                PO List 核销表（.xlsx / .xls / .csv），按「{currentRoleMeta.name}」权限自动流转
              </span>
            </div>
          </div>
        )}

        {/* Scrollable Conversation Canvas */}
        <div className="chat-scroll">
          <div className="chat-container">
            {loadingSession ? (
              <div className="center-loading">
                <Loader2 size={22} className="spin" />
                <span>正在恢复对话记录…</span>
              </div>
            ) : messages.length === 0 ? (
              /* CONVERSATIONAL WELCOME & ROLE BRIEFING */
              <div className="briefing-view">
                <div className="briefing-hero">
                  <div className="briefing-hero-top">
                    <div className="ai-avatar large">
                      <Sparkles size={18} />
                    </div>
                    <div className="briefing-hero-body">
                      <div className="briefing-greeting">
                        <span>你好，{currentRoleMeta.name}</span>
                        <span
                          className={`agent-badge ${getAgentBadgeClass(
                            briefing?.agent_tag || 'Agent 2 执行风控',
                          )}`}
                        >
                          {formatAgentDisplayName(briefing?.agent_tag)}
                        </span>
                      </div>
                      <p className="briefing-role-desc">
                        {currentRoleMeta.description}
                      </p>
                    </div>
                  </div>

                  {/* How to interact with O-Agent in 1 glance */}
                  <div className="how-to-chat-strip">
                    <div className="how-to-item">
                      <FileSpreadsheet size={15} className="how-to-icon" />
                      <div>
                        <strong>直接发送表单：</strong>
                        <span>{currentRoleMeta.formsToDrop}</span>
                      </div>
                    </div>
                    <div className="how-to-item">
                      <MessageSquareText size={15} className="how-to-icon" />
                      <div>
                        <strong>直接对话交办：</strong>
                        <span>{currentRoleMeta.dutiesHint}</span>
                      </div>
                    </div>
                  </div>

                  {loadingBriefing ? (
                    <div className="briefing-skeleton">
                      <Loader2 size={16} className="spin" />
                      <span>O-Agent 正在为你梳理今日待办与预警…</span>
                    </div>
                  ) : briefingError ? (
                    <div className="briefing-error-box">
                      <p>{briefingError}</p>
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() =>
                          void loadBriefingForRole(role, roleGenRef.current)
                        }
                      >
                        <RefreshCw size={13} /> 重试连接
                      </button>
                    </div>
                  ) : briefing?.assistant_message &&
                    briefing.cards?.[0]?.summary !==
                      briefing.assistant_message ? (
                    <MarkdownLite
                      text={briefing.assistant_message}
                      className="briefing-prose"
                    />
                  ) : null}
                </div>

                {/* Natural Conversational Reply Starters */}
                {briefing &&
                  briefing.suggested_prompts &&
                  briefing.suggested_prompts.length > 0 && (
                    <div className="scenario-section">
                      <div className="scenario-heading">
                        <span>你可以直接对我说（点一下即发送，或直接拖入 Excel / CSV）：</span>
                      </div>
                      <div className="scenario-grid">
                        {briefing.suggested_prompts.slice(0, 6).map((prompt, idx) => (
                          <button
                            key={`${prompt}-${idx}`}
                            type="button"
                            id={`starter-prompt-${idx}`}
                            className="scenario-capsule"
                            disabled={sending}
                            onClick={() => void handleSendMessage(prompt)}
                          >
                            <span className="scenario-quote">“</span>
                            <span className="scenario-text">{prompt}</span>
                            <span className="scenario-quote">”</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                {/* Briefing Read-Only Summary Cards */}
                {briefing && briefing.cards && briefing.cards.length > 0 && (
                  <div className="briefing-cards">
                    {briefing.cards.map((card, idx) => (
                      <DecisionCardView
                        key={`brief-${idx}-${card.title}`}
                        card={card}
                        currentRole={role}
                        busyActionId={busyActionId}
                        onExecuteAction={handleDownloadAttachment}
                      />
                    ))}
                  </div>
                )}
              </div>
            ) : (
              /* CONVERSATION STREAM */
              <div className="message-stream">
                {messages.map((msg, mIdx) => {
                  const isUser = msg.role === 'user';
                  const isLastAssistant =
                    !isUser && mIdx === messages.length - 1;

                  if (isUser) {
                    return (
                      <div key={mIdx} className="msg-row is-user">
                        <div className="user-bubble">
                          {msg.uploaded_file && (
                            <div className="uploaded-file-chip">
                              <FileSpreadsheet size={15} />
                              <span>{msg.uploaded_file}</span>
                            </div>
                          )}
                          <div className="user-text">{msg.content}</div>
                        </div>
                      </div>
                    );
                  }

                  const rep = msg.reply;
                  const cards = rep?.cards ?? [];
                  const prompts = rep?.suggested_prompts ?? [];
                  const agentTag = rep?.agent_tag || 'Agent 2 执行风控';
                  const feishuEv = rep?.feishu_event;

                  return (
                    <div key={mIdx} className="msg-row is-assistant">
                      <div className="ai-avatar">
                        <Sparkles size={15} />
                      </div>
                      <div className="assistant-col">
                        <div className="assistant-meta">
                          <span
                            className={`agent-badge ${getAgentBadgeClass(
                              agentTag,
                            )}`}
                          >
                            {formatAgentDisplayName(agentTag)}
                          </span>
                        </div>

                        {(rep?.assistant_message || msg.content) && (
                          <div className="assistant-bubble">
                            <MarkdownLite
                              text={rep?.assistant_message || msg.content}
                            />
                          </div>
                        )}

                        {cards.length > 0 && (
                          <div className="assistant-cards">
                            {cards.map((card, cIdx) => (
                              <DecisionCardView
                                key={`${mIdx}-card-${cIdx}`}
                                card={card}
                                currentRole={role}
                                busyActionId={busyActionId}
                                onExecuteAction={handleDownloadAttachment}
                              />
                            ))}
                          </div>
                        )}

                        {feishuEv && (
                          <div className="feishu-receipt-pill is-static">
                            <Bell size={13} />
                            <span>
                              飞书看板协同事件已记录：{feishuEv.action}
                              {feishuEv.batch_id
                                ? `（批次 #${feishuEv.batch_id} · ${formatBatchStatus(
                                    feishuEv.status,
                                  )}）`
                                : ''}
                            </span>
                          </div>
                        )}

                        {isLastAssistant && prompts.length > 0 && (
                          <div className="followup-bar">
                            <span className="followup-label">你可以接着对我说</span>
                            <div className="followup-pills">
                              {prompts.map((p, pIdx) => (
                                <button
                                  key={`${p}-${pIdx}`}
                                  type="button"
                                  className="followup-pill"
                                  disabled={sending}
                                  onClick={() => void handleSendMessage(p)}
                                >
                                  {p}
                                </button>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}

                {sending && (
                  <div className="msg-row is-assistant">
                    <div className="ai-avatar">
                      <Sparkles size={15} />
                    </div>
                    <div className="thinking-pill">
                      <Loader2 size={14} className="spin" />
                      <span>O-Agent 正在核对表单与供应链规则…</span>
                    </div>
                  </div>
                )}

                <div ref={streamEndRef} />
              </div>
            )}
          </div>
        </div>

        {/* Pure Chat + File-Send Composer */}
        <div className="composer-wrap">
          <div className="composer-inner">
            {pendingFile && (
              <div className="pending-file-bar">
                <div className="pending-file-info">
                  <FileSpreadsheet size={16} />
                  <span className="pending-file-name">{pendingFile.name}</span>
                  <span className="pending-file-tip">
                    （可直接按回车发送，或输入指令如「只分析12月23日的PO的异常」后一并发送）
                  </span>
                </div>
                <button
                  type="button"
                  className="pending-file-remove"
                  onClick={() => setPendingFile(null)}
                  disabled={sending}
                >
                  ✕ 移除
                </button>
              </div>
            )}
            <div className="composer-box">
              <input
                ref={fileInputRef}
                id="file-upload-input"
                type="file"
                accept=".xlsx,.xls,.csv"
                className="hidden-input"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = '';
                  if (file) stageFile(file);
                }}
              />
              <button
                type="button"
                id="btn-attach-file"
                className="composer-attach-btn"
                title="选择 Excel / CSV 表单（可选完直接发送，或补充筛选日期后一并发送）"
                disabled={sending}
                onClick={() => fileInputRef.current?.click()}
              >
                <Paperclip size={17} />
                <span>发表单</span>
              </button>

              <textarea
                ref={textareaRef}
                id="chat-composer-input"
                rows={1}
                value={inputText}
                disabled={sending}
                onChange={(e) => setInputText(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={
                  pendingFile
                    ? '可直接按 Enter 立即发送该表单，或输入本次要求（如：只分析12月23日的PO的异常）后按 Enter…'
                    : currentRoleMeta.placeholder
                }
              />

              <button
                type="button"
                id="btn-send-message"
                className="send-btn"
                disabled={sending || (!inputText.trim() && !pendingFile)}
                onClick={() => void handleSendMessage()}
                title="发送给 O-Agent (Enter)"
              >
                {sending ? (
                  <Loader2 size={16} className="spin" />
                ) : (
                  <Send size={16} />
                )}
              </button>
            </div>
            <div className="composer-hint">
              支持拖入表单后输入指定日期校验（如「只分析12月23日的PO异常」）或直接按回车发送 ·
              当前岗位「{currentRoleMeta.name}」权限自动生效
            </div>
          </div>
        </div>
      </main>

      {/* LLM Config Modal */}
      <LlmConfigModal
        open={settingsOpen}
        role={role}
        onClose={() => setSettingsOpen(false)}
        onSaved={(cfg) => {
          pushToast(
            cfg.mode === 'external'
              ? `已切换至外部大模型（${cfg.model || '已配置'}）`
              : '已切换至本地零配置内核',
            'success',
          );
        }}
      />

      {/* Floating Toasts */}
      {toasts.length > 0 && (
        <div className="toast-stack" aria-live="polite">
          {toasts.map((t) => (
            <div key={t.id} className={`toast-item tone-${t.tone}`}>
              {t.text}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

export default App;
