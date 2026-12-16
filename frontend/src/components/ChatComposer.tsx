import {
  PaperClipOutlined,
  SendOutlined,
  StopOutlined
} from "@ant-design/icons";
import { Button, Tooltip, Upload } from "antd";

import type { UploadedItem } from "../types";

interface ChatComposerProps {
  connected: boolean;
  isCancelling: boolean;
  isRunning: boolean;
  isUploading: boolean;
  onCancel: () => void;
  onQueryChange: (value: string) => void;
  onSubmit: () => void;
  onUpload: (items: UploadedItem[]) => Promise<void> | void;
  query: string;
  stagedItems: UploadedItem[];
  uploadedItems: UploadedItem[];
  onStagedItemsChange: (items: UploadedItem[]) => void;
}

function uniqueUploadedItems(items: UploadedItem[]): UploadedItem[] {
  const names = new Set<string>();
  return items.filter((item) => {
    if (names.has(item.name)) {
      return false;
    }
    names.add(item.name);
    return true;
  });
}

export function ChatComposer({
  connected,
  isCancelling,
  isRunning,
  isUploading,
  onCancel,
  onQueryChange,
  onStagedItemsChange,
  onSubmit,
  onUpload,
  query,
  stagedItems,
  uploadedItems
}: ChatComposerProps) {
  const hasStagedFiles = stagedItems.length > 0;
  const canSubmit = connected && !isRunning && !isUploading && !hasStagedFiles && query.trim().length > 0;

  function handleAttachmentChange(items: UploadedItem[]) {
    const nextItems = uniqueUploadedItems(items);
    if (nextItems.length === 0) {
      return;
    }

    onStagedItemsChange(nextItems);
    void Promise.resolve(onUpload(nextItems)).finally(() => {
      onStagedItemsChange([]);
    });
  }

  return (
    <section className="chat-composer" aria-label="发送研搜任务">
      {uploadedItems.length > 0 ? (
        <div className="attachment-strip" aria-label="当前会话附件">
          {uploadedItems.map((item) => (
            <span className="attachment-pill" key={`${item.uid}-${item.name}`}>
              <PaperClipOutlined aria-hidden />
              {item.name}
            </span>
          ))}
        </div>
      ) : null}

      {hasStagedFiles ? (
        <div className="attachment-strip" aria-label="待上传附件">
          {stagedItems.map((item) => (
            <span className="attachment-pill attachment-pill--pending" key={item.uid}>
              <PaperClipOutlined aria-hidden />
              {item.name}
            </span>
          ))}
          {isUploading ? <span className="attachment-uploading">正在上传…</span> : null}
        </div>
      ) : null}

      <div className="composer-shell">
        <textarea
          aria-label="研搜任务"
          disabled={isRunning}
          onChange={(event) => onQueryChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || event.keyCode === 229) return;
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              if (canSubmit && !event.repeat) onSubmit();
            }
          }}
          placeholder="输入研究问题，或上传文件进行分析…"
          value={query}
        />

        <div className="composer-toolbar">
          <div className="composer-left-actions">
            <Upload
              beforeUpload={(file, batch) => {
                if (batch[0].uid === file.uid) {
                  handleAttachmentChange(batch.map(raw => ({
                    uid: raw.uid, name: raw.name, size: raw.size, raw
                  })));
                }
                return Upload.LIST_IGNORE;
              }}
              disabled={isRunning || isUploading}
              multiple
              showUploadList={false}
            >
              <Tooltip title="选择附件">
                <Button
                  aria-label="选择附件"
                  className="composer-icon-button"
                  disabled={isRunning || isUploading}
                  icon={<PaperClipOutlined />}
                  shape="circle"
                />
              </Tooltip>
            </Upload>
          </div>

          <span className="keyhint">{!connected ? "等待连接" : isUploading ? "正在上传" : isRunning ? "正在研究…" : "Enter 发送 · Shift + Enter 换行"}</span>
          <Tooltip title={isRunning ? "取消当前任务" : "发送任务"}>
            <Button
              aria-label={isRunning ? "取消当前任务" : "发送任务"}
              className={isRunning ? "send-button send-button--cancel" : "send-button"}
              disabled={isRunning ? isCancelling : !canSubmit}
              icon={isRunning ? <StopOutlined /> : <SendOutlined />}
              loading={isCancelling}
              onClick={isRunning ? onCancel : onSubmit}
              shape="circle"
              type="primary"
            />
          </Tooltip>
        </div>
      </div>
    </section>
  );
}
