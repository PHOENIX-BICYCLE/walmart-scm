import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Bell,
  Box,
  Compass,
  FileSpreadsheet,
  Hash,
  Loader2,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Paperclip,
  RefreshCw,
  Send,
  Sparkles,
  Table2,
  Upload,
  X,
} from 'lucide-react';
import {
  ApiError,
  downloadWithRole,
  getBriefing,
  getHealth,
  getSessionDetail,
  getSessions,
  sendAction,
  sendChat,
  uploadFile,
} from './api';
import { DecisionCardView } from './components/DecisionCardView';
import { DrawerPanel } from './components/DrawerPanel';
import type { DrawerStore } from './components/DrawerPanel';
import { LlmConfigModal } from './components/LlmConfigModal';
import { MarkdownLite } from './components/MarkdownLite';
import { Sidebar } from './components/Sidebar';
import { ToolTracesBar } from './components/ToolTracesBar';
import { formatBatchStatus, ROLE_MAP } from './types';
import type {
  Action,
  DecisionCardTable,
  Drawer,
  DrawerTab,
  EventItem,
  HealthStatus,
  Message,
  Obj,
  PackingOption,
  Reply,
  RiskItem,
  Role,
  Session,
  TowerRow,
} from './types';

type ToastItem = {
  id: number;
  tone: 'info' | 'success' | 'error';
  text: string;
};

const DRAWER_TAB_LABEL: Record<DrawerTab, string> = {
  detail: '明细表',
  packing: '2D 排装',
  tower: '全链路控制塔',
  feishu: '飞书协同流',
};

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

function parseDrawerPatch(hint: Drawer): Partial<DrawerStore> {
  const data = hint.data || {};
  if (hint.tab === 'detail') {
    return {
      detail: {
        title: typeof data.title === 'string' ? data.title : undefined,
        table: data.table as DecisionCardTable | undefined,
      },
    };
  }
  if (hint.tab === 'packing') {
    return {
      packing: {
        batch_id: typeof data.batch_id === 'number' ? data.batch_id : undefined,
        options: Array.isArray(data.options)
          ? (data.options as PackingOption[])
          : [],
        selected_index:
          typeof data.selected_index === 'number' ? data.selected_index : 0,
      },
    };
  }
  if (hint.tab === 'tower') {
    return {
      tower: {
        rows: Array.isArray(data.rows) ? (data.rows as TowerRow[]) : [],
        risks: Array.isArray(data.risks) ? (data.risks as RiskItem[]) : [],
      },
    };
  }
  if (hint.tab === 'feishu') {
    return {
      feishu: {
        events: Array.isArray(data.events) ? (data.events as EventItem[]) : [],
      },
    };
  }
  return {};
}

export const App: React.FC = () => {
  const [role, setRole] = useState<Role>('ops_tang');
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [healthOnline, setHealthOnline] = useState(false);

  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string>('');
  const [activeTitle, setActiveTitle] = useState<string>('新对话 · 今日晨报');

  const [briefing, setBriefing] = useState<Reply | null>(null);
  const [loadingBriefing, setLoadingBriefing] = useState(false);
  const [briefingError, setBriefingError] = useState<string | null>(null);

  const [messages, setMessages] = useState<Message[]>([]);
  const [loadingSession, setLoadingSession] = useState(false);
  const [sending, setSending] = useState(false);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);

  const [inputText, setInputText] = useState('');
  const [showBatchInput, setShowBatchInput] = useState(false);
  const [uploadBatchId, setUploadBatchId] = useState('');
  const [isDragging, setIsDragging] = useState(false);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<DrawerTab>('detail');
  const [drawerStore, setDrawerStore] = useState<DrawerStore>({});
  const [hasDrawerUnread, setHasDrawerUnread] = useState(false);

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

  const applyReplySideEffects = useCallback(
    (reply: Reply, autoOpenDrawer: boolean) => {
      if (reply.drawer_hint) {
        const patch = parseDrawerPatch(reply.drawer_hint);
        setDrawerStore((prev) => ({ ...prev, ...patch }));
        setDrawerTab(reply.drawer_hint.tab);
        if (autoOpenDrawer) {
          setDrawerOpen(true);
          setHasDrawerUnread(false);
        } else {
          setHasDrawerUnread(true);
        }
      }
      if (reply.feishu_event) {
        setDrawerStore((prev) => {
          const existing = prev.feishu?.events ?? [];
          const next = [
            reply.feishu_event!,
            ...existing.filter(
              (ev) =>
                reply.feishu_event?.id === undefined ||
                ev.id !== reply.feishu_event.id,
            ),
          ];
          return { ...prev, feishu: { events: next } };
        });
      }
    },
    [],
  );

  const refreshSessionsList = useCallback(async (targetRole: Role, gen: number) => {
    try {
      const res = await getSessions(targetRole);
      if (roleGenRef.current !== gen) return;
      setSessions(Array.isArray(res.sessions) ? res.sessions : []);
    } catch {
      // silent if backend agent not yet ready
    }
  }, []);

  const loadBriefingForRole = useCallback(
    async (targetRole: Role, gen: number) => {
      setLoadingBriefing(true);
      setBriefingError(null);
      try {
        const rep = await getBriefing(targetRole);
        if (roleGenRef.current !== gen) return;
        setBriefing(rep);
        applyReplySideEffects(rep, false);
      } catch (err) {
        if (roleGenRef.current !== gen) return;
        const msg =
          err instanceof ApiError
            ? err.message
            : '暂时无法连接 AI 智能体服务，请确认后端 8098 端口已启动。';
        setBriefingError(msg);
        setBriefing(null);
      } finally {
        if (roleGenRef.current === gen) {
          setLoadingBriefing(false);
        }
      }
    },
    [applyReplySideEffects],
  );

  // Load briefing & sessions whenever role changes (strictly resets session)
  useEffect(() => {
    const gen = ++roleGenRef.current;
    setActiveSessionId('');
    setActiveTitle('新对话 · 今日晨报');
    setMessages([]);
    setSessions([]);
    setDrawerStore({});
    setHasDrawerUnread(false);
    setUploadBatchId('');
    setShowBatchInput(false);
    setBusyActionId(null);
    setSending(false);

    void loadBriefingForRole(role, gen);
    void refreshSessionsList(role, gen);
  }, [role, loadBriefingForRole, refreshSessionsList]);

  const handleRoleChange = (nextRole: Role) => {
    if (nextRole === role) return;
    setRole(nextRole);
    pushToast(`已切换至「${ROLE_MAP[nextRole].shortLabel}」，已重置当前会话`, 'info');
  };

  const handleNewChat = () => {
    const gen = roleGenRef.current;
    setActiveSessionId('');
    setActiveTitle('新对话 · 今日晨报');
    setMessages([]);
    setInputText('');
    void loadBriefingForRole(role, gen);
  };

  const handleRefreshBriefing = () => {
    const gen = roleGenRef.current;
    if (messages.length > 0) {
      setActiveSessionId('');
      setActiveTitle('新对话 · 今日晨报');
      setMessages([]);
    }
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

      // Restore latest drawer_hint from session messages if present
      for (let i = loadedMsgs.length - 1; i >= 0; i--) {
        const hint = loadedMsgs[i].reply?.drawer_hint;
        if (hint) {
          setDrawerStore((prev) => ({ ...prev, ...parseDrawerPatch(hint) }));
          setDrawerTab(hint.tab);
          setHasDrawerUnread(true);
          break;
        }
      }
    } catch (err) {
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
    const text = (textOverride ?? inputText).trim();
    if (!text || sending) return;

    const gen = roleGenRef.current;
    const nowIso = new Date().toISOString();

    if (!textOverride) {
      setInputText('');
    }
    if (messages.length === 0) {
      setActiveTitle(text.length > 24 ? `${text.slice(0, 24)}…` : text);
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
      applyReplySideEffects(reply, true);
      void refreshSessionsList(role, gen);
    } catch (err) {
      if (roleGenRef.current !== gen) return;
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

  const handleExecuteAction = async (action: Action, resolvedPayload: Obj) => {
    if (busyActionId || sending) return;

    // 1) Direct authenticated Blob download when payload carries download_url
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
        pushToast(`已开始下载：${filename}`, 'success');
      } catch (err) {
        pushToast(
          err instanceof Error ? err.message : '文件下载失败',
          'error',
        );
      } finally {
        setBusyActionId(null);
      }
      return;
    }

    // 2) Standard /api/agent/action dispatch
    const gen = roleGenRef.current;
    setBusyActionId(action.action_id);
    const nowIso = new Date().toISOString();

    if (messages.length === 0) {
      setActiveTitle(action.label);
    }

    setMessages((prev) => [
      ...prev,
      {
        role: 'user',
        content: `执行操作：${action.label}`,
        created_at: nowIso,
      },
    ]);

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
      applyReplySideEffects(reply, true);
      void refreshSessionsList(role, gen);

      // If this was an export action and reply contains a download_url, trigger authenticated Blob download
      if (action.endpoint_action === 'export') {
        const returnedUrl = findDownloadUrlInReply(reply);
        if (returnedUrl) {
          try {
            const filename = await downloadWithRole(role, returnedUrl);
            pushToast(`已导出并开始下载：${filename}`, 'success');
          } catch (dlErr) {
            pushToast(
              dlErr instanceof Error ? dlErr.message : '自动下载失败，请点击卡片按钮重试',
              'error',
            );
          }
        }
      }
    } catch (err) {
      if (roleGenRef.current !== gen) return;
      const errMsg =
        err instanceof Error ? err.message : '操作执行失败，请稍后重试';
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
                title: '操作未执行',
                summary: errMsg,
                badges: [err instanceof ApiError ? `HTTP ${err.status}` : '错误'],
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
        setBusyActionId(null);
      }
    }
  };

  const handleUploadFile = async (file: File) => {
    if (sending) return;
    const lower = file.name.toLowerCase();
    if (
      !lower.endsWith('.xlsx') &&
      !lower.endsWith('.xls') &&
      !lower.endsWith('.csv')
    ) {
      pushToast('仅支持上传 Excel / CSV 文件（.xlsx / .xls / .csv）', 'error');
      return;
    }

    const gen = roleGenRef.current;
    const nowIso = new Date().toISOString();
    const batchTrim = uploadBatchId.trim();

    if (messages.length === 0) {
      setActiveTitle(`上传分析 · ${file.name}`);
    }

    setMessages((prev) => [
      ...prev,
      {
        role: 'user',
        content: batchTrim
          ? `已上传文件（指定批次 #${batchTrim}）`
          : '已上传表格文件，请自动解析并给出处置建议',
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
        batchTrim || undefined,
      );
      if (roleGenRef.current !== gen) return;
      setActiveSessionId(reply.session_id);
      setUploadBatchId('');
      setShowBatchInput(false);
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: reply.assistant_message,
          created_at: new Date().toISOString(),
          reply,
        },
      ]);
      applyReplySideEffects(reply, true);
      void refreshSessionsList(role, gen);
    } catch (err) {
      if (roleGenRef.current !== gen) return;
      const errMsg =
        err instanceof Error ? err.message : '文件上传分析失败，请重试';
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
                title: '表格解析受阻',
                summary: errMsg,
                badges: [err instanceof ApiError ? `HTTP ${err.status}` : '上传异常'],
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

  // Drag & drop handlers across the whole main workspace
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
      void handleUploadFile(dropped);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleSendMessage();
    }
  };

  const openDrawerTo = (hint?: Drawer) => {
    if (hint) {
      setDrawerStore((prev) => ({ ...prev, ...parseDrawerPatch(hint) }));
      setDrawerTab(hint.tab);
    }
    setDrawerOpen(true);
    setHasDrawerUnread(false);
  };

  const currentRoleMeta = ROLE_MAP[role];

  return (
    <div className="app-shell">
      {/* Left Sidebar */}
      <Sidebar
        collapsed={sidebarCollapsed}
        role={role}
        sessions={sessions}
        activeSessionId={activeSessionId}
        health={health}
        healthOnline={healthOnline}
        drawerOpen={drawerOpen}
        hasDrawerUnread={hasDrawerUnread}
        onToggleCollapse={() => setSidebarCollapsed((v) => !v)}
        onRoleChange={handleRoleChange}
        onNewChat={handleNewChat}
        onSelectSession={handleSelectSession}
        onOpenSettings={() => setSettingsOpen(true)}
        onToggleDrawer={() => {
          setDrawerOpen((v) => !v);
          setHasDrawerUnread(false);
        }}
      />

      {/* Center Main Chat Area */}
      <main
        className={`chat-main ${isDragging ? 'is-dragging' : ''}`}
        onDragEnter={handleDragEnter}
        onDragLeave={handleDragLeave}
        onDragOver={handleDragOver}
        onDrop={handleDrop}
      >
        {/* Top Clean Status Header */}
        <header className="chat-header">
          <div className="chat-header-left">
            {sidebarCollapsed && (
              <button
                type="button"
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
                backgroundColor: `${currentRoleMeta.accent}0F`,
              }}
            >
              {currentRoleMeta.shortLabel}
            </span>
          </div>

          <div className="chat-header-right">
            <button
              type="button"
              className="header-btn"
              onClick={handleRefreshBriefing}
              disabled={loadingBriefing}
              title="回到并刷新今日晨报"
            >
              <RefreshCw
                size={14}
                className={loadingBriefing ? 'spin' : ''}
              />
              <span>刷新今日晨报</span>
            </button>
            <button
              type="button"
              className={`header-btn ${drawerOpen ? 'is-active' : ''}`}
              onClick={() => {
                setDrawerOpen((v) => !v);
                setHasDrawerUnread(false);
              }}
              title="展开或收起右侧透明数据看板"
            >
              {drawerOpen ? (
                <PanelRightClose size={15} />
              ) : (
                <PanelRightOpen size={15} />
              )}
              <span>{drawerOpen ? '收起看板' : '右侧看板'}</span>
              {hasDrawerUnread && !drawerOpen && <span className="unread-dot" />}
            </button>
          </div>
        </header>

        {/* Drag Overlay */}
        {isDragging && (
          <div className="drop-overlay">
            <div className="drop-overlay-card">
              <Upload size={34} />
              <strong>松开鼠标，立即交给 AI 分析</strong>
              <span>
                自动识别客户 Line Level 订单表、修订日志（RevLog）或 PO List
                出运核销表（.xlsx / .xls / .csv）
              </span>
            </div>
          </div>
        )}

        {/* Scrollable Chat / Briefing Canvas */}
        <div className="chat-scroll">
          <div className="chat-container">
            {loadingSession ? (
              <div className="center-loading">
                <Loader2 size={22} className="spin" />
                <span>正在恢复历史对话与决策卡…</span>
              </div>
            ) : messages.length === 0 ? (
              /* WELCOME & DAILY BRIEFING */
              <div className="briefing-view">
                <div className="briefing-hero">
                  <div className="briefing-hero-top">
                    <div className="ai-avatar large">
                      <Sparkles size={18} />
                    </div>
                    <div>
                      <div className="briefing-greeting">
                        你好，{currentRoleMeta.name}
                        {briefing?.agent_tag && (
                          <span
                            className={`agent-badge ${getAgentBadgeClass(
                              briefing.agent_tag,
                            )}`}
                          >
                            {briefing.agent_tag}
                          </span>
                        )}
                      </div>
                      <p className="briefing-role-desc">
                        {currentRoleMeta.description}
                      </p>
                    </div>
                  </div>

                  {loadingBriefing ? (
                    <div className="briefing-skeleton">
                      <Loader2 size={16} className="spin" />
                      <span>正在为你汇总今日供应链晨报与待拍板事项…</span>
                    </div>
                  ) : briefingError ? (
                    <div className="briefing-error-box">
                      <p>{briefingError}</p>
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={handleRefreshBriefing}
                      >
                        <RefreshCw size={13} /> 重试加载晨报
                      </button>
                    </div>
                  ) : briefing ? (
                    <>
                      <ToolTracesBar traces={briefing.tool_traces} />
                      {briefing.assistant_message &&
                        briefing.cards?.[0]?.summary !==
                          briefing.assistant_message && (
                          <MarkdownLite
                            text={briefing.assistant_message}
                            className="briefing-prose"
                          />
                        )}
                    </>
                  ) : null}
                </div>

                {/* 6 One-Click Scenario Capsules (above the fold for instant onboarding) */}
                {briefing &&
                  briefing.suggested_prompts &&
                  briefing.suggested_prompts.length > 0 && (
                    <div className="scenario-section">
                      <div className="scenario-heading">
                        <span>一键快捷场景 · 点一下直接让 AI 帮你办</span>
                      </div>
                      <div className="scenario-grid">
                        {briefing.suggested_prompts.slice(0, 6).map((prompt, idx) => (
                          <button
                            key={`${prompt}-${idx}`}
                            type="button"
                            className="scenario-capsule"
                            disabled={sending}
                            onClick={() => void handleSendMessage(prompt)}
                          >
                            <span className="scenario-idx">{idx + 1}</span>
                            <span className="scenario-text">{prompt}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                {/* Briefing Decision Cards (up to 3) */}
                {briefing && briefing.cards && briefing.cards.length > 0 && (
                  <div className="briefing-cards">
                    {briefing.cards.map((card, idx) => (
                      <DecisionCardView
                        key={`brief-${idx}-${card.title}`}
                        card={card}
                        currentRole={role}
                        busyActionId={busyActionId}
                        onExecuteAction={handleExecuteAction}
                        onSwitchRoleHint={handleRoleChange}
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
                  const traces = rep?.tool_traces ?? [];
                  const prompts = rep?.suggested_prompts ?? [];
                  const agentTag = rep?.agent_tag || 'Agent 2 执行风控';
                  const drawerHint = rep?.drawer_hint;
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
                            {agentTag}
                          </span>
                          {drawerHint && (
                            <button
                              type="button"
                              className="drawer-jump-pill"
                              onClick={() => openDrawerTo(drawerHint)}
                            >
                              {drawerHint.tab === 'packing' && <Box size={12} />}
                              {drawerHint.tab === 'detail' && <Table2 size={12} />}
                              {drawerHint.tab === 'tower' && <Compass size={12} />}
                              {drawerHint.tab === 'feishu' && <Bell size={12} />}
                              <span>
                                查看右侧{DRAWER_TAB_LABEL[drawerHint.tab] || '看板'}
                              </span>
                            </button>
                          )}
                        </div>

                        <ToolTracesBar traces={traces} />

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
                                onExecuteAction={handleExecuteAction}
                                onSwitchRoleHint={handleRoleChange}
                              />
                            ))}
                          </div>
                        )}

                        {feishuEv && (
                          <button
                            type="button"
                            className="feishu-receipt-pill"
                            onClick={() => {
                              setDrawerTab('feishu');
                              setDrawerOpen(true);
                              setHasDrawerUnread(false);
                            }}
                          >
                            <Bell size={13} />
                            <span>
                              飞书协同已推送：{feishuEv.action}（批次 #
                              {feishuEv.batch_id} · {formatBatchStatus(feishuEv.status)}）
                            </span>
                            <span className="pill-link">查看记录</span>
                          </button>
                        )}

                        {isLastAssistant && prompts.length > 0 && (
                          <div className="followup-bar">
                            <span className="followup-label">下一步你可以问</span>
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
                      <span>正在调用确定性供应链引擎计算并生成方案卡…</span>
                    </div>
                  </div>
                )}

                <div ref={streamEndRef} />
              </div>
            )}
          </div>
        </div>

        {/* Minimalist Bottom Composer */}
        <div className="composer-wrap">
          <div className="composer-inner">
            {showBatchInput && (
              <div className="batch-tag-bar">
                <Hash size={13} />
                <span>上传 PO List 拆柜核销时可选填目标批次号：</span>
                <input
                  type="text"
                  value={uploadBatchId}
                  onChange={(e) =>
                    setUploadBatchId(e.target.value.replace(/[^\d]/g, ''))
                  }
                  placeholder="如 260（留空则自动识别订单/修订表）"
                />
                <button
                  type="button"
                  className="icon-btn tiny"
                  onClick={() => {
                    setShowBatchInput(false);
                    setUploadBatchId('');
                  }}
                >
                  <X size={13} />
                </button>
              </div>
            )}

            <div className="composer-box">
              <input
                ref={fileInputRef}
                type="file"
                accept=".xlsx,.xls,.csv"
                className="hidden-input"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = '';
                  if (file) void handleUploadFile(file);
                }}
              />
              <button
                type="button"
                className="composer-icon-btn"
                title="上传 Excel / CSV（支持客户订单表、修订表或 PO List 核销表）"
                disabled={sending}
                onClick={() => fileInputRef.current?.click()}
              >
                <Paperclip size={18} />
              </button>

              <button
                type="button"
                className={`composer-batch-toggle ${
                  showBatchInput || uploadBatchId ? 'is-active' : ''
                }`}
                title="上传 PO List 核销表时指定批次号"
                onClick={() => setShowBatchInput((v) => !v)}
              >
                <Hash size={13} />
                <span>{uploadBatchId ? `#${uploadBatchId}` : '核销批次'}</span>
              </button>

              <textarea
                ref={textareaRef}
                rows={1}
                value={inputText}
                disabled={sending}
                onChange={(e) => setInputText(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="说一句大白话（如「试算 260 装柜」「查 PO 0130813953」），或拖入 Excel…"
              />

              <button
                type="button"
                className="send-btn"
                disabled={sending || !inputText.trim()}
                onClick={() => void handleSendMessage()}
                title="发送 (Enter)"
              >
                {sending ? (
                  <Loader2 size={16} className="spin" />
                ) : (
                  <Send size={16} />
                )}
              </button>
            </div>
            <div className="composer-hint">
              Enter 发送 · Shift+Enter 换行 · 支持拖拽上传 .xlsx / .xls / .csv ·
              生产锁单受 423 防覆盖保护
            </div>
          </div>
        </div>
      </main>

      {/* Right Collapsible Transparent Light Drawer */}
      <DrawerPanel
        open={drawerOpen}
        activeTab={drawerTab}
        store={drawerStore}
        role={role}
        onClose={() => setDrawerOpen(false)}
        onSelectTab={(tab) => setDrawerTab(tab)}
        onAskAi={(prompt) => {
          void handleSendMessage(prompt);
        }}
        onUpdateStore={(patch) =>
          setDrawerStore((prev) => ({ ...prev, ...patch }))
        }
      />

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
