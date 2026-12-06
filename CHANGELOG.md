# 更新记录

## 1.1.0 - 2026-12-06

- 手册 Bark 通知改为 POST UTF-8 JSON，避免中文摘要编码后导致 GET URL 过长。
- 根据完整请求的字节大小选择推送模式；默认不超过 2048 字节时发送完整摘要，否则发送标题和 Artifact 详情提示。
- 每次通知上传完整 Markdown 摘要和 PDF 链接，Artifact 保留 90 天，下载需要登录 GitHub。
- 先保存 RSS/基线并上传 Artifact，再发送通知；Bark 失败仅记 warning，不重试。
- PDF workflow 支持手动 `resend_latest`，仅补发最近一轮源运行对应的目标，不改写 RSS 或 Release 基线。
