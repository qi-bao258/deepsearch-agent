import { Alert, App, Button, Drawer, Input, Popconfirm, Spin, Tag } from "antd";
import { useEffect, useState } from "react";
import { accountApi } from "../lib/api";

const titles = {chat:"主模型", fast:"快速模型", embedding:"知识库向量模型", search:"联网搜索", ragflow:"备用知识库"};
const sources = {custom:"已自定义", env:"环境配置", shared:"沿用主模型", missing:"未配置"};
type Service = { id: keyof typeof titles; host: string; model: string; source: keyof typeof sources };

export function ModelKeys({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp();
  useEffect(() => { void load(); }, []);
  const [services, setServices] = useState<Service[]>([]);
  const [drafts, setDrafts] = useState<Record<string,string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  async function load() {

    setError("");
    setBusy("loading");
    try {
      setServices(await accountApi<Service[]>("/model-keys"));
    } catch {
      setError("无法读取模型配置，请确认后端和管理员权限。");
    } finally {setBusy("");}
  }

  async function save(id: Service["id"], restore=false) {
    const value = drafts[id]?.trim();
    if (!restore && (!value || !/^[!-~]{8,512}$/.test(value))) {
      message.warning("请输入 8–512 位 API Key，不要包含空格或换行");
      return;
    }
    setBusy(id);
    try {
      const next = await accountApi<Service[]>("/model-keys/"+id, restore?"DELETE":"PUT", restore?undefined:{value});
      setServices(next);
      setDrafts(old=>({...old,[id]:""}));
      message.success(titles[id]+(restore?"已恢复默认配置":"密钥已保存，新任务将使用此密钥"));
    } catch (e) {
      message.error(e instanceof Error ? e.message : "保存失败，请重试");
    } finally {setBusy("");}
  }

  return (
    <Drawer className="keys-panel" title="模型配置" width="min(100vw, 530px)" open
      destroyOnHidden onClose={onClose}>
      <p className="keys-note">输入对应服务的 API Key，逐项保存。设置对所有用户生效，留空不修改。已保存的密钥不会回显。</p>
      {error ? <Alert type="error" message={error} action={<Button onClick={load}>重试</Button>}/> :
        busy==="loading" ? <Spin/> : services.map(({id,model,host,source})=>
        <section className="key-card" key={id}>
          <div className="key-heading">
            <label htmlFor={"key-"+id}>{titles[id]}</label>
            <Tag color={source==="missing"?"orange":source==="shared"?"blue":"green"}>{sources[source]}</Tag>
          </div>
          <div className="key-meta">{model} · {host}</div>
          <div className="key-input">
            <Input.Password id={"key-"+id} aria-label={titles[id]+" API Key"} autoComplete="new-password"
              spellCheck={false} placeholder={source==="missing"?"粘贴 API Key":"粘贴新的 API Key"}
              value={drafts[id] || ""} disabled={busy===id}
              onChange={e=>setDrafts({...drafts,[id]:e.target.value})}
              onPressEnter={()=>{if(!busy)void save(id);}}/>
            <Button type="primary" loading={busy===id} disabled={!!busy || !drafts[id]?.trim()}
              onClick={()=>save(id)}>保存</Button>
          </div>
          {source==="custom" && <Popconfirm title="移除自定义密钥并恢复默认配置？"
            description="若没有默认密钥，此服务可能不可用。" okText="恢复" cancelText="取消" onConfirm={()=>save(id,true)}>
            <Button size="small" type="link" disabled={!!busy}>恢复默认配置</Button>
          </Popconfirm>}
        </section>)}
      <p className="keys-note">快速模型默认共用主模型密钥。保存只检查格式，不会发起计费请求。备用 RAGFlow 不会自动替换本地知识库。</p>
    </Drawer>
  );
}
