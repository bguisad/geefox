import { useI18n } from "@/i18n";

export function agentEndpointOrigin(value: string) {
  try {
    const url = new URL(value);
    return (url.protocol === "http:" || url.protocol === "https:") && !url.username && !url.password && !url.hash
      ? url.origin : null;
  } catch {
    return null;
  }
}

export function getAgentKeyPlaceholder(baseUrl: string, saved?: { baseUrl: string; apiKeyMasked: string } | null) {
  const origin = agentEndpointOrigin(baseUrl);
  return origin && saved && origin === agentEndpointOrigin(saved.baseUrl) ? saved.apiKeyMasked : undefined;
}

export function AgentApiKeyField({ id, value, placeholder, disabled, onChange }: {
  id: string;
  value: string;
  placeholder?: string;
  disabled?: boolean;
  onChange: (apiKey: string) => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <div className="desktop-agent-key-label">
        <label htmlFor={id}><strong>API Key</strong></label>
        <p id={`${id}-help`}>{placeholder ? t("已配置 API Key，留空沿用。") : t("请输入模型服务提供的 API Key。")}</p>
      </div>
      <input id={id} className="desktop-field-input desktop-agent-setting-input" type="password"
        aria-describedby={`${id}-help`} autoComplete="new-password" value={value}
        placeholder={placeholder} disabled={disabled} onChange={(event) => onChange(event.target.value)} />
    </>
  );
}
