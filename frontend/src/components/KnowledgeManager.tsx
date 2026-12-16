import {
  BookOutlined, CloseOutlined, CloudUploadOutlined, FileTextOutlined,
  ReloadOutlined, SearchOutlined
} from "@ant-design/icons";
import {
  Alert, AutoComplete, Button, Checkbox, Drawer, Input, Progress, Tag, Upload
} from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  getKbRebuildStatus, listKbDocuments, triggerKbRebuild, uploadKbDocuments
} from "../lib/api";
import type { KbDocumentsResponse, KbRebuildStatus } from "../types";

interface KnowledgeManagerProps {
  authEnabled: boolean;
  open: boolean;
  onClose: () => void;
}

const formats = [".pdf", ".docx", ".xlsx", ".md", ".txt", ".csv"];
const stages: Record<string, string> = {
  parsing: "解析文档", embedding: "向量化", saving: "写入索引"
};

function formatSize(bytes: number) {
  return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.ceil(bytes / 1024)} KB`;
}

const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"
});

function errorText(error: unknown) {
  if ((error as { status?: number })?.status === 503) {
    return "当前服务未开放知识库写入，请联系管理员检查鉴权配置。";
  }
  return error instanceof Error ? error.message : "请求失败，请稍后重试。";
}

export function KnowledgeManager({ open, onClose, authEnabled }: KnowledgeManagerProps) {
  const [library, setLibrary] = useState<KbDocumentsResponse>();
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [category, setCategory] = useState("未分类");
  const [overwrite, setOverwrite] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [warning, setWarning] = useState("");
  const [feedback, setFeedback] = useState("");
  const [uploading, setUploading] = useState(false);
  const [starting, setStarting] = useState(false);
  const [rebuild, setRebuild] = useState<KbRebuildStatus>();
  const [blocked, setBlocked] = useState(false);
  const [triggerError, setTriggerError] = useState("");
  const [statusError, setStatusError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [search, setSearch] = useState("");
  const generation = useRef(0);

  const reload = useCallback(async () => {
    const current = ++generation.current;
    setLoading(true);
    setLoadError("");
    try {
      const result = await listKbDocuments();
      if (current === generation.current) {
        setLibrary(result);
        if (result.write_enabled) setBlocked(false);
      }
    } catch (error) {
      if (current === generation.current) setLoadError(errorText(error));
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setSearch("");
    setTriggerError("");
    setOverwrite(false);
    void reload();
    return () => { generation.current++; };
  }, [open, reload]);

  const building = rebuild?.status === "building";
  useEffect(() => {
    if (!open || starting) return;
    let disposed = false;
    let timer: number | undefined;
    async function check() {
      try {
        const state = await getKbRebuildStatus();
        if (disposed) return;
        setStatusError("");
        setRebuild(state);
        if (state.status === "building") {
          timer = window.setTimeout(check, 2000);
        } else if (building) {
          void reload();
        }
      } catch {
        if (!disposed) setStatusError("暂时无法获取索引状态，请刷新重试。");
      }
    }
    timer = window.setTimeout(check, building ? 2000 : 0);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [open, starting, building, refresh, reload]);

  const docs = library?.documents ?? [];
  const categories = Array.from(new Set(["未分类", ...docs.map(doc => doc.category)]));
  const visible = docs.filter(doc =>
    `${doc.category}/${doc.name}`.toLowerCase().includes(search.trim().toLowerCase())
  );
  const pending = docs.filter(doc => !doc.indexed).length;
  const limit = library?.max_file_bytes ?? 20 * 1048576;
  const readOnly = library?.write_enabled === false || blocked;
  const busy = uploading || starting || building;
  const validCategory = /^[\p{L}\p{N}_-]{1,40}$/u.test(category.trim());

  function selectFiles(batch: File[]) {
    const next = [...files];
    const errors = new Set<string>();
    for (const file of batch) {
      if (!formats.some(ext => file.name.toLowerCase().endsWith(ext))) errors.add("含不支持的格式");
      else if (!file.size) errors.add("含空文件");
      else if (file.size > limit) errors.add("有文件超出大小限制");
      else if (next.some(f => f.name === file.name)) errors.add("已跳过重复文件名");
      else if (next.length >= 10) errors.add("每批最多 10 份，超出部分未添加");
      else next.push(file);
    }
    setFiles(next);
    setWarning([...errors].join("。"));
    setFeedback("");
    setOverwrite(false);
  }

  async function upload() {
    if (busy || !files.length || !validCategory || readOnly) return;
    const name = category.trim();
    if (!overwrite && files.some(file => docs.some(doc => doc.category === name && doc.name === file.name))) {
      setWarning("该分类已有同名文档，请重命名或确认覆盖。");
      return;
    }
    setUploading(true);
    setWarning("");
    setFeedback("");
    try {
      const result = await uploadKbDocuments(files, name, overwrite);
      setFiles(files.filter(f => !result.accepted.includes(f.name)));
      setOverwrite(false);
      if (result.accepted.length) {
        setFeedback(`已入库 ${result.accepted.length} 份文档，请重建索引。`);
        await reload();
      }
      setWarning(result.rejected.map(item => `${item.name}：${item.reason}`).join("\n"));
    } catch (error) {
      if ((error as {status?: number})?.status === 503) setBlocked(true);
      setWarning(errorText(error));
    } finally {
      setUploading(false);
    }
  }

  async function rebuildIndex() {
    if (busy || readOnly) return;
    setTriggerError("");
    setStarting(true);
    setStatusError("");
    try {
      await triggerKbRebuild();
      setFeedback("");
      setRebuild({ status:"building", stage:"parsing", progress:0, docs:0, chunks:0,
        last_error:"", started_at:Date.now()/1000, finished_at:0 });
    } catch (error) {
      if ((error as {status?: number})?.status === 503) setBlocked(true);
      setTriggerError(errorText(error));
      if ((error as {status?: number})?.status === 409) setRefresh(n => n + 1);
    } finally {
      setStarting(false);
    }
  }

  const status = building
    ? `${stages[rebuild.stage] || "正在重建"} · ${rebuild.progress}%`
    : pending ? `${pending} 份待重建` : docs.length ? "全部已索引" : "暂无资料";

  return (
    <Drawer className="kb-drawer" title={<><BookOutlined /> 知识库管理</>}
      width="min(100vw, 580px)" open={open} onClose={onClose} destroyOnHidden>
      <div className="kb-panel">
        {library && library.write_enabled === undefined && !authEnabled && !readOnly &&
          <Alert type="info" showIcon message="当前未启用登录，服务默认限制入库与重建。已有资料可正常检索。" />}
        {readOnly && <Alert type="info" showIcon message="当前仅可查看文档，上传和重建需要管理员开启写入权限。" />}
        <section className="kb-section">
          <h3>上传文档</h3>
          <Upload.Dragger className="kb-uploader" accept={formats.join(",")} multiple
            disabled={busy || readOnly} showUploadList={false}
            beforeUpload={(file, batch) => {
              if (file.uid === batch[0].uid) selectFiles(batch);
              return Upload.LIST_IGNORE;
            }}>
            <CloudUploadOutlined className="kb-cloud" />
            <strong>点击选择或拖入文档</strong>
            <small>PDF、DOCX、XLSX、MD、TXT、CSV · 每份 ≤ {formatSize(limit)}</small>
          </Upload.Dragger>
          {files.length > 0 && <div className="kb-queue">
            <div className="kb-row">
              <strong>待入库 {files.length} / 10</strong>
              <Button type="link" size="small" disabled={uploading}
                onClick={() => { setFiles([]); setWarning(""); setOverwrite(false); }}>清空</Button>
            </div>
            <ul aria-label="待入库文件">
              {files.map(file => <li key={file.name}>
                <span>{file.name}</span><small>{formatSize(file.size)}</small>
                <Button type="text" size="small" aria-label={`移除 ${file.name}`} icon={<CloseOutlined />}
                  disabled={uploading} onClick={() => {
                    setFiles(files.filter(f => f !== file)); setWarning(""); setOverwrite(false);
                  }} />
              </li>)}
            </ul>
          </div>}
          <div className="kb-upload-options">
            <label htmlFor="kb-category">文档分类</label>
            <AutoComplete id="kb-category" aria-label="文档分类" value={category} allowClear
              disabled={busy || readOnly} status={validCategory ? undefined : "error"}
              options={categories.map(value => ({value}))}
              onChange={value => {setCategory(value ?? ""); setOverwrite(false);}}
              placeholder="选择已有分类或输入新名称" />
            {!validCategory && <small role="alert">请输入 1–40 个字母、汉字、数字、下划线或连字符。</small>}
            <div className="kb-row">
              <Checkbox checked={overwrite} disabled={busy || readOnly}
                onChange={e => setOverwrite(e.target.checked)}>覆盖该分类下的同名文档</Checkbox>
              <Button type="primary" loading={uploading} onClick={upload}
                disabled={!files.length || busy || !validCategory || readOnly || loading || !!loadError}>
                {files.length ? `入库（${files.length}）` : "入库"}
              </Button>
            </div>
          </div>
          {warning && <Alert type="warning" showIcon message={warning} />}
          {feedback && <Alert type="success" showIcon message={feedback} />}
        </section>

        <section className="kb-section" aria-live="polite">
          <div className="kb-row">
            <h3>检索索引</h3>
            <Button icon={<ReloadOutlined />} onClick={rebuildIndex} loading={starting || building}
              disabled={busy || readOnly || !docs.length || !!statusError || !!loadError}>
              {building ? "重建中" : rebuild?.status === "failed" ? "重试重建" : "重建索引"}
            </Button>
          </div>
          {!loadError && library && !statusError && <div className="kb-meta">{status}
            {rebuild?.status === "success" && !pending && docs.length > 0 && ` · ${rebuild.chunks} 个片段`}
          </div>}
          {building && <Progress percent={rebuild.progress} showInfo={false} status="active" />}
          {rebuild?.status === "failed" && <Alert type="error" showIcon message={rebuild.last_error || "索引重建失败"} />}
          {triggerError && <Alert type="warning" showIcon message={triggerError} />}
          {statusError && <Alert type="warning" message={statusError}
            action={<Button size="small" onClick={() => setRefresh(n=>n+1)}>刷新</Button>} />}
        </section>

        <section className="kb-section">
          <div className="kb-row">
            <h3>已入库文档{library && `（${docs.length}）`}</h3>
            <Button type="text" icon={<ReloadOutlined />} loading={loading}
              onClick={() => { void reload(); setRefresh(n=>n+1); }}>刷新</Button>
          </div>
          {loadError ? <Alert type="error" showIcon message={loadError} /> :
            loading && !library ? <span role="status">正在读取文档…</span> :
            !docs.length ? <span className="kb-meta">还没有文档，上传后可在这里查看索引状态。</span> :
            <>
              <Input allowClear aria-label="搜索文档" prefix={<SearchOutlined />} placeholder="按文件名或分类搜索"
                value={search} onChange={event=>setSearch(event.target.value)} />
              {!visible.length && <span className="kb-meta">没有匹配的文档</span>}
              <ul className="kb-doc-list">
                {visible.map(doc => <li key={doc.category + "/" + doc.name}>
                  <div className="kb-file-title"><FileTextOutlined /><span className="kb-doc-name">{doc.name}</span></div>
                  <div className="kb-doc-meta">
                    <Tag>{doc.category}</Tag><span>{formatSize(doc.size)}</span>
                    <time>{dateFormat.format(doc.mtime * 1000)}</time>
                    <Tag color={doc.indexed ? "success" : "warning"}>{doc.indexed ? "已索引" : "待重建"}</Tag>
                  </div>
                </li>)}
              </ul>
            </>}
        </section>
      </div>
    </Drawer>
  );
}
