"""在线会话图编排（阶段 7.3，D16）。

只服务在线入口：graph 节点 1:1 包装澄清内核，用 checkpointer 承接跨请求恢复。
评测链路（``sqlmate.evaluation`` / ``sqlmate.agent``）不得导入本包。
"""
