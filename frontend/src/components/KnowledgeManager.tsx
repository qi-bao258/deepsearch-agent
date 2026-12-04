import { BookOutlined, CheckCircleOutlined, CloudUploadOutlined, ReloadOutlined } from "@ant-design/icons";
import {
  Alert,
  App as AntApp,
  AutoComplete,
  Button,
  Checkbox,
  Drawer,
  Progress,
  Space,
  Tag,
  Typography,
  Upload
} from "antd";
import type { UploadFile } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  getKbRebuildStatus,
  listKbCategories,
  listKbDocuments,
  triggerKbRebuild,
  uploadKbDocuments
} from "../lib/api";
import type { KbDocument, KbRebuildStatus, KbRejection } from "../types";

interface KnowledgeManagerProps {
  open: boolean;
  onClose: () => void;
}

const SUPPORTED_ACCEPT = ".pdf,.docx,.xlsx,.md,.txt,.csv";
const KB_UPLOAD_MAX_MB = 20;

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) {
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function formatTime(mtime: number): string {
  const date = new Date(mtime * 1000);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  return date.toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit"
  });
}

const STAGE_LABELS: Record<string, string> = {
  parsing: "解析文档",
  embedding: "向量化",
  saving: "写入索引"
};

export function KnowledgeManager({ open, onClose }: KnowledgeManagerProps) {
  const { message } = AntApp.useApp();
  const [categoryOptions, setCategoryOptions] = useState<{ value: string }[]>([]);
  const [category, setCategory] = useState("未分类");
  const [overwrite, setOverwrite] = useState(false);
  const [stagedFiles, setStagedFiles] = useState<UploadFile[]>([]);
  const [uploading, setUploading] = useState(false);
  const [accepted, setAccepted] = useState<string[]>([]);
  const [rejected, setRejected] = useState<KbRejection[]>([]);
  const [documents, setDocuments] = useState<KbDocument[]>([]);
  const [rebuild, setRebuild] = useState<KbRebuildStatus | null>(null);
  const pollRef = useRef<number | null>(null);

  /** 刷新文档清单与分类下拉 */
  const refreshDocuments = useCallback(async () => {
    try {
      const [categories, docs] = await Promise.all([listKbCategories(), listKbDocuments()]);
      setCategoryOptions(categories.categories.map((c) => ({ value: c.name })));
      setDocuments(docs.documents);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "知识库信息加载失败");
    }
  }, [message]);

  /** building 期间每 2s 轮询一次重建状态，结束时刷新文档清单并停止轮询 */
  const startPolling = useCallback(() => {
    if (pollRef.current !== null) {
      return;
    }
    pollRef.current = window.setInterval(async () => {
      try {
        const status = await getKbRebuildStatus();
        setRebuild(status);
        if (status.status !== "building") {
          if (pollRef.current !== null) {
            window.clearInterval(pollRef.current);
            pollRef.current = null;
          }
          if (status.status === "success") {
            message.success(`索引重建完成：${status.docs} 份文档 / ${status.chunks} 个片段`);
          }
          void refreshDocuments();
        }
      } catch {
        // 单次轮询失败不打断周期，连续失败时用户可关闭抽屉重试
      }
    }, 2000);
  }, [message, refreshDocuments]);

  const stopPolling = useCallback(() => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  // 抽屉打开时加载初始状态；检测到 building 立即接上轮询
  useEffect(() => {
    if (!open) {
      stopPolling();
      return;
    }
    setAccepted([]);
    setRejected([]);
    void refreshDocuments();
    void getKbRebuildStatus()
      .then((status) => {
        setRebuild(status);
        if (status.status === "building") {
          startPolling();
        }
      })
      .catch(() => undefined);
    return stopPolling;
  }, [open, refreshDocuments, startPolling, stopPolling]);

  // 组件卸载兜底清理
  useEffect(() => stopPolling, [stopPolling]);

  async function handleUpload() {
    const rawFiles = stagedFiles
      .map((item) => item.originFileObj)
      .filter((f): f is NonNullable<typeof f> => Boolean(f));
    if (rawFiles.length === 0) {
      message.warning("请先选择要入库的文档");
      return;
    }
    const name = category.trim();
    if (!name) {
      message.warning("请填写知识库分类");
      return;
    }
    setUploading(true);
    try {
      const response = await uploadKbDocuments(rawFiles, name, overwrite);
      setAccepted(response.accepted);
      setRejected(response.rejected);
      setStagedFiles([]);
      if (response.accepted.length > 0) {
        message.success(`${response.accepted.length} 个文档已入库，建议立即重建索引`);
      }
      await refreshDocuments();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "上传失败");
    } finally {
      setUploading(false);
    }
  }

  async function handleRebuild() {
    try {
      await triggerKbRebuild();
      setRebuild((previous) =>
        previous
          ? { ...previous, status: "building", progress: 0, stage: "parsing", last_error: "" }
          : {
              status: "building",
              progress: 0,
              stage: "parsing",
              docs: 0,
              chunks: 0,
              last_error: "",
              started_at: Date.now() / 1000,
              finished_at: 0
            }
      );
      startPolling();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "重建触发失败");
    }
  }

  const building = rebuild?.status === "building";

  return (
    <Drawer
      className="kb-drawer"
      title={
        <Space>
          <BookOutlined aria-hidden />
          知识库管理
        </Space>
      }
      width={560}
      open={open}
      onClose={onClose}
      destroyOnClose
    >
      <Typography.Paragraph type="secondary" className="kb-hint">
        上传的文档会先做格式、大小与解析预检，入库后需要重建索引才能被研搜助手检索到。
      </Typography.Paragraph>

      {/* 上传区 */}
      <section className="kb-section">
        <span className="kb-section-title">上传文档</span>
        <Upload.Dragger
          className="kb-uploader"
          accept={SUPPORTED_ACCEPT}
          multiple
          fileList={stagedFiles}
          maxCount={10}
          beforeUpload={() => false}
          onChange={({ fileList }) => setStagedFiles(fileList)}
        >
          <p className="ant-upload-drag-icon">
            <CloudUploadOutlined aria-hidden />
          </p>
          <p className="ant-upload-text">拖拽或点击选择文档</p>
          <p className="ant-upload-hint">
            支持 PDF / Word / Excel / Markdown / TXT / CSV，单文件 ≤ {KB_UPLOAD_MAX_MB} MB
          </p>
        </Upload.Dragger>

        <Space className="kb-upload-options" direction="vertical" style={{ width: "100%" }}>
          <AutoComplete
            className="kb-category-input"
            value={category}
            onChange={(value) => setCategory(value)}
            options={categoryOptions}
            placeholder="知识库分类（可输入新建）"
            filterOption={false}
          />
          <Checkbox checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)}>
            覆盖同名文档（默认拒绝同名同大小的重复上传）
          </Checkbox>
          <Button
            type="primary"
            icon={<CloudUploadOutlined aria-hidden />}
            loading={uploading}
            disabled={stagedFiles.length === 0}
            onClick={handleUpload}
          >
            入库 {stagedFiles.length > 0 ? `(${stagedFiles.length})` : ""}
          </Button>
        </Space>
      </section>

      {/* 上传结果 */}
      {accepted.length > 0 ? (
        <Alert
          className="kb-result-alert"
          type="success"
          showIcon
          icon={<CheckCircleOutlined aria-hidden />}
          message={`已入库 ${accepted.length} 个文档：${accepted.join("、")}`}
        />
      ) : null}
      {rejected.map((item) => (
        <Alert
          key={item.name}
          className="kb-result-alert"
          type="error"
          showIcon
          message={`${item.name}：${item.reason}`}
        />
      ))}

      {/* 重建索引 */}
      <section className="kb-section">
        <span className="kb-section-title">重建索引</span>
        <Space className="kb-rebuild-actions" wrap>
          <Button
            icon={<ReloadOutlined aria-hidden />}
            onClick={handleRebuild}
            disabled={Boolean(building)}
          >
            {building ? "重建中…" : rebuild?.status === "failed" ? "重试重建" : "重建索引"}
          </Button>
          {rebuild && rebuild.status !== "idle" ? (
            <span className="kb-rebuild-meta">
              {building
                ? `${STAGE_LABELS[rebuild.stage] || rebuild.stage} ${rebuild.progress}%`
                : `${rebuild.docs} 份文档 / ${rebuild.chunks} 个片段`}
            </span>
          ) : null}
        </Space>
        {building ? (
          <Progress
            className="kb-progress"
            percent={rebuild?.progress ?? 0}
            status="active"
            strokeColor={{ from: "#1677ff", to: "#36cfc9" }}
          />
        ) : null}
        {rebuild?.status === "failed" ? (
          <Alert
            className="kb-result-alert"
            type="error"
            showIcon
            message={`重建失败：${rebuild.last_error || "未知错误"}`}
            description="修正问题后点击「重试重建」即可，重建是幂等操作。"
          />
        ) : null}
      </section>

      {/* 已入库文档 */}
      <section className="kb-section">
        <span className="kb-section-title">
          已入库文档（{documents.length}）
        </span>
        {documents.length === 0 ? (
          <Typography.Paragraph type="secondary">知识库暂无文档</Typography.Paragraph>
        ) : (
          <ul className="kb-doc-list">
            {documents.map((doc) => (
              <li key={`${doc.category}/${doc.name}`} className="kb-doc-item">
                <span className="kb-doc-name" title={`${doc.category}/${doc.name}`}>
                  {doc.name}
                </span>
                <span className="kb-doc-meta">
                  <Tag>{doc.category}</Tag>
                  <span>{formatSize(doc.size)}</span>
                  <span>{formatTime(doc.mtime)}</span>
                  {doc.indexed ? (
                    <Tag color="success">已索引</Tag>
                  ) : (
                    <Tag color="warning">待重建</Tag>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </Drawer>
  );
}
