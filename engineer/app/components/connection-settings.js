"use client";

import Button from "./ui/button";
import Icon from "./ui-icon";
import IconButton from "./ui/icon-button";
import { useRef, useState } from "react";
import { modelChoices } from "../lib/model-choices";

function ConnectionForm({ mode, current, onSaved, pending, setPending }) {
  const model = mode === "model";
  const [error, setError] = useState("");
  const [passed, setPassed] = useState(false);

  async function submit(event) {
    event.preventDefault();
    if (pending) return;
    const action = event.nativeEvent.submitter?.value || "save";
    const reset = action === "reset";
    const form = new FormData(event.currentTarget);
    const payload = reset ? { mode, reset, profileId: current.id } : { mode, profileId: current.id, url: form.get("url"),
      name: form.get("name"), key: form.get("key"), clearKey: form.has("clearKey"),
      test: action === "vision" ? "vision" : action === "test" };
    setError("");
    setPassed(false);
    setPending(action);
    try {
      const response = await fetch("/api/connections", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const settings = await response.json();
      if (!response.ok) {
        setError(settings.error || "保存失败，请重试。");
        return;
      }
      if (action === "test" || action === "vision") setPassed(action);
      else onSaved(settings.settings, mode, reset, settings.profileId);
    } catch {
      setError("无法连接本地服务，请重试。");
    } finally {
      setPending("");
    }
  }

  return <form className="connection-form" onSubmit={submit} onChange={() => { setPassed(false); setError(""); }}>
    <p>{model ? "使用 OpenAI 官方接口或兼容 Chat Completions 的服务。" :
      "填写智能体的完整 POST 地址。接口接收 messages，返回 text 和可选的 fileId。"}</p>
    <fieldset className="connection-fields" data-tutorial-target="connection-fields" disabled={Boolean(pending)}>
    <legend>连接信息</legend>
    <label>{model ? "API 基础地址" : "智能体接口地址"}
      <input type="url" name="url" maxLength={2048} required defaultValue={current.url}
        placeholder={model ? "https://api.openai.com/v1" : "http://127.0.0.1:8080/chat"} />
    </label>
    {model && <label>模型名称
      <input name="name" maxLength={250} required defaultValue={current.name} placeholder="填写服务提供的模型 ID" />
    </label>}
    <label>{model ? "API 密钥" : "Bearer Token（可选）"}
      <input type="password" name="key" autoComplete="new-password" maxLength={4096}
        required={model && !current.keySet} placeholder={current.keySet ? "已保存，留空沿用同一地址的密钥" : ""} />
    </label>
    {!model && current.keySet && <label className="clear-key">
      <input type="checkbox" name="clearKey" />移除已保存的令牌
    </label>}
    </fieldset>
    {error && <p role="alert" className="settings-error">{error}</p>}
    {passed && <p role="status" className="settings-notice">{passed === "vision"
      ? "图片测试通过。保存后，在对话中选择此模型即可识图。"
      : "连接成功，接口返回了有效回复。"}</p>}
    <div className="settings-actions">
      <Button variant="primary" type="submit" value="save" disabled={pending}>{pending === "save" ? "正在保存…" : "保存配置"}</Button>
      <button type="submit" value="test" disabled={pending}>{pending === "test" ? "正在测试…" : "测试连接"}</button>
      {model && <button type="submit" value="vision" disabled={pending}>
        {pending === "vision" ? "正在识图…" : "测试图片识别"}
      </button>}
      {current.override && <button type="submit" formNoValidate value="reset" disabled={pending}>清除本次配置</button>}
    </div>
  </form>;
}

export default function ConnectionSettings({ settings, onSaved, onModelConfigured }) {
  const dialog = useRef(null);
  const saved = useRef(false);
  const mode = "model";
  const [pending, setPending] = useState("");
  const [editing, setEditing] = useState("");
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState("");
  const [analysisStatus, setAnalysisStatus] = useState("");
  const choices = modelChoices(settings);
  const analysisId = settings.analysisProfileId || "";
  const current = mode === "agent" ? settings.agent :
    settings.models.find(profile => profile.id === editing) ?? settings.modelDefaults;

  async function selectAnalysisModel(profileId) {
    setPending("analysis");
    setAnalysisStatus("正在保存…");
    try {
      const response = await fetch("/api/connections", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "analysis", profileId }),
      });
      const result = await response.json();
      if (!response.ok) {
        setAnalysisStatus(result.error || "保存失败，请重试。");
        return;
      }
      onSaved(result.settings, "analysis");
      setAnalysisStatus(profileId ? "已保存，下次意图识别或需求分析时生效。" : "已恢复跟随对话模型。");
    } catch {
      setAnalysisStatus("无法连接本地服务，请重试。");
    } finally {
      setPending("");
    }
  }

  return <>
    <button type="button" className="settings-toggle icon-label" data-tutorial-target="connect" aria-label="模型接入" aria-haspopup="dialog" title="管理大模型连接配置" onClick={() => {
      saved.current = false;
      setNotice("");
      setAnalysisStatus("");
      setVersion(value => value + 1);
      dialog.current.showModal();
    }}><Icon name="cpu" /><span>模型接入</span></button>
    <dialog ref={dialog} className="settings-dialog" aria-labelledby="settings-heading" aria-describedby="settings-description" onClose={() => {
      if (saved.current) onModelConfigured?.();
    }}
      onCancel={event => { if (pending) event.preventDefault(); }}>
      <div className="settings-dialog-content">
        <div className="settings-heading">
          <h2 id="settings-heading">模型接入设置</h2>
          <IconButton icon="close" label="关闭模型接入设置" disabled={pending} onClick={() => dialog.current.close()} />
        </div>
        <p className="settings-note" id="settings-description">配置加密保存在本地服务中。使用同一浏览器打开此工作台，重启后也可继续使用。</p>
        <div className="model-profile-picker">
          <label htmlFor="analysis-model">轻量级模型</label>
          <select id="analysis-model" aria-describedby="analysis-model-help" value={analysisId}
            disabled={Boolean(pending || settings.presetsLoading)} onChange={event => selectAnalysisModel(event.target.value)}>
            <option value="">跟随对话模型</option>
            {analysisId && !choices.some(item => item.value === `model:${analysisId}`) &&
              <option disabled value={analysisId}>已选模型暂不可用</option>}
            {choices.map(({ value, name }) => {
              const id = value.slice("model:".length);
              const custom = settings.models.find(item => item.id === id);
              return <option key={id} value={id}>{name} · {custom ? new URL(custom.url).host : id === "default" ? "默认" : "预设"}</option>;
            })}
          </select>
          <small id="analysis-model-help">用于意图识别、SolidWorks 需求分析和局部纠错。主对话、建模及参数验收仍使用对话模型。</small>
          {analysisStatus && <small role="status">{analysisStatus}</small>}
        </div>
        {mode === "model" && <label className="model-profile-picker">模型配置
          <select value={editing} disabled={pending} onChange={event => { setEditing(event.target.value); setNotice(""); }}>
            <option value="">新增模型</option>
            {settings.models.map(profile => <option key={profile.id} value={profile.id}>{profile.name} · {new URL(profile.url).host}</option>)}
          </select>
        </label>}
        <ConnectionForm key={`${mode}-${editing}-${version}`} mode={mode} current={current}
          pending={pending} setPending={setPending} onSaved={(next, savedMode, reset, profileId) => {
            setAnalysisStatus(reset && analysisId === profileId ? "轻量级模型已恢复跟随对话模型。" : "");
            saved.current = savedMode === "model" && !reset;
            if (savedMode === "model") setEditing(reset ? "" : profileId);
            onSaved(next, savedMode, reset, profileId);
            setNotice(reset ? "已清除本次配置。" : "已保存，可在对话中使用。");
            setVersion(value => value + 1);
          }} />
        <p className="settings-notice" role="status">{notice}</p>
      </div>
      <div className="workbench-tutorial-slot" data-tutorial-slot />
    </dialog>
  </>;
}
