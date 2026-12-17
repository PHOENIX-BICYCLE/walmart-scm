import React, { useEffect, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  Globe,
  KeyRound,
  Loader2,
  Lock,
  ShieldCheck,
  X,
} from 'lucide-react';
import { getLlmConfig, saveLlmConfig } from '../api';
import type { Config, Role } from '../types';

interface LlmConfigModalProps {
  open: boolean;
  role: Role;
  onClose: () => void;
  onSaved?: (cfg: Config) => void;
}

export const LlmConfigModal: React.FC<LlmConfigModalProps> = ({
  open,
  role,
  onClose,
  onSaved,
}) => {
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [mode, setMode] = useState<'local' | 'external'>('local');
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [hasApiKey, setHasApiKey] = useState(false);
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [clearKey, setClearKey] = useState(false);

  const canEdit = role === 'approver_mini';

  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoading(true);
    setError(null);
    setSuccessMsg(null);
    setApiKeyInput('');
    setClearKey(false);

    getLlmConfig(role)
      .then((cfg) => {
        if (!active) return;
        setMode(cfg.mode === 'external' ? 'external' : 'local');
        setBaseUrl(cfg.base_url || '');
        setModel(cfg.model || '');
        setHasApiKey(Boolean(cfg.has_api_key));
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : '读取模型配置失败');
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [open, role]);

  if (!open) return null;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canEdit) return;
    setSaving(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const payload: {
        mode: 'local' | 'external';
        base_url: string;
        model: string;
        api_key?: string;
      } = {
        mode,
        base_url: baseUrl.trim(),
        model: model.trim(),
      };
      if (clearKey) {
        payload.api_key = '';
      } else if (apiKeyInput.trim()) {
        payload.api_key = apiKeyInput.trim();
      }
      const updated = await saveLlmConfig(role, payload);
      setMode(updated.mode === 'external' ? 'external' : 'local');
      setBaseUrl(updated.base_url || '');
      setModel(updated.model || '');
      setHasApiKey(Boolean(updated.has_api_key));
      setApiKeyInput('');
      setClearKey(false);
      setSuccessMsg('模型配置已保存生效');
      onSaved?.(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存模型配置失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-label="模型与推理内核设置"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <div>
            <h3>模型设置</h3>
            <p>在零配置本地内核与外部大模型 API 之间随时切换</p>
          </div>
          <button type="button" className="icon-btn" onClick={onClose}>
            <X size={18} />
          </button>
        </div>

        {!canEdit && (
          <div className="modal-notice warning">
            <Lock size={15} />
            <span>
              当前角色为只读视图。仅 <strong>Mini（锁单审批人）</strong>{' '}
              可修改模型配置，您可在左侧角色切换器切换至 Mini 后保存。
            </span>
          </div>
        )}

        {error && <div className="modal-notice danger">{error}</div>}
        {successMsg && (
          <div className="modal-notice success">
            <CheckCircle2 size={15} />
            <span>{successMsg}</span>
          </div>
        )}

        {loading ? (
          <div className="modal-loading">
            <Loader2 size={20} className="spin" />
            <span>正在读取当前配置…</span>
          </div>
        ) : (
          <form onSubmit={handleSave} className="modal-form">
            <div className="mode-grid">
              <button
                type="button"
                disabled={!canEdit}
                className={`mode-option ${mode === 'local' ? 'is-selected' : ''}`}
                onClick={() => setMode('local')}
              >
                <Cpu size={18} />
                <div>
                  <strong>本地零配置内核（推荐）</strong>
                  <span>确定性意图路由 + 本地文案，零费用、数据不出本机</span>
                </div>
              </button>
              <button
                type="button"
                disabled={!canEdit}
                className={`mode-option ${mode === 'external' ? 'is-selected' : ''}`}
                onClick={() => setMode('external')}
              >
                <Globe size={18} />
                <div>
                  <strong>外部大模型 API</strong>
                  <span>OpenAI 兼容接口，增强自由对话理解与总结润色</span>
                </div>
              </button>
            </div>

            {mode === 'external' && (
              <div className="modal-fields">
                <label className="field-group">
                  <span>API Base URL</span>
                  <input
                    type="text"
                    value={baseUrl}
                    disabled={!canEdit}
                    onChange={(e) => setBaseUrl(e.target.value)}
                    placeholder="例如：https://api.openai.com/v1"
                  />
                </label>

                <label className="field-group">
                  <span>模型名称（Model）</span>
                  <input
                    type="text"
                    value={model}
                    disabled={!canEdit}
                    onChange={(e) => setModel(e.target.value)}
                    placeholder="例如：gpt-4o-mini / qwen-plus / deepseek-chat"
                  />
                </label>

                <div className="field-group">
                  <div className="field-label-row">
                    <span>
                      <KeyRound size={13} /> API Key
                    </span>
                    {hasApiKey && (
                      <span className="key-status-pill">
                        {clearKey ? '保存后将清除密钥' : '已安全保存密钥'}
                      </span>
                    )}
                  </div>
                  <div className="key-input-row">
                    <input
                      type="password"
                      value={apiKeyInput}
                      disabled={!canEdit || clearKey}
                      onChange={(e) => setApiKeyInput(e.target.value)}
                      placeholder={
                        hasApiKey
                          ? '留空保留现有密钥，输入新密钥则覆盖'
                          : '输入您的 API Key（后端加密/仅本地保存，绝不回传）'
                      }
                    />
                    {hasApiKey && canEdit && (
                      <button
                        type="button"
                        className={`clear-key-btn ${clearKey ? 'is-active' : ''}`}
                        onClick={() => {
                          setClearKey((v) => !v);
                          setApiKeyInput('');
                        }}
                      >
                        {clearKey ? '取消清除' : '清除密钥'}
                      </button>
                    )}
                  </div>
                </div>
              </div>
            )}

            <div className="security-footnote">
              <ShieldCheck size={15} />
              <span>
                安全承诺：外部大模型仅用于意图解析与回复润色，绝不直接调用写接口或生成核销量；所有出站摘要经后端{' '}
                <code>sanitize_for_llm</code> 自动脱敏，机密报价与原表绝不出境。
              </span>
            </div>

            <div className="modal-footer">
              <button
                type="button"
                className="btn-secondary"
                onClick={onClose}
              >
                关闭
              </button>
              {canEdit && (
                <button
                  type="submit"
                  className="btn-primary"
                  disabled={saving}
                >
                  {saving && <Loader2 size={14} className="spin" />}
                  保存配置
                </button>
              )}
            </div>
          </form>
        )}
      </div>
    </div>
  );
};
