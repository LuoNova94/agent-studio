# P4 协作边界与受控集成

P4 将编排、执行、持久状态和集成分开：Orchestrator 只选择与分派，Harness 以不可变 Run 身份执行受控工具，SQLite Store 在事务中拥有共享记录，Delivery/Integration 只把经过复验和精确批准的候选按 FIFO 集成。直接让 Agent 写公共分支或让 Renderer 访问数据库会缩短路径，却会绕过身份、恢复和审批证据；因此不采用。模型配置与 Agent 身份版本分别绑定，讨论意见与已批准的正式决策分别保存；P5 独立评价保持在该边界之外，不能以 P4 的复验替代。
