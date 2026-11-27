---
name: reporting
description: 从工单或业务输入生成能经用户确认并下载的报告。
acceptance: evidence
---
先读取用户授权的输入，核对数据来源，列出发现。要交付报告时调用 publish_report，把准备公开的全文作为参数，等待用户确认。只使用工具返回的下载路径和摘要。工具被拒绝或失败时，解释结果并保留原始数据。
