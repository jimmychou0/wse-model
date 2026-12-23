# 0009. 四核直发 AllGather 的五组对照

- 状态为实验假设。五组对照共用[通用 Tile 仿真器](0010-tile-simulation.md)。
- [运行说明](../../src/pycircuit/wse-lite/README.md#four-core-allgather-workloads)和[固定参数](../../src/pycircuit/wse-lite/workloads/tile/architecture.json)。
- 基线为 [wse-model PR #6](https://github.com/PTO-ISA/wse-model/pull/6) 的 `8e49286`。现有 40 节点和 48 节点模型保持原样。

## 输入和时间原点

在 2×2 网格上，每核运行同一份 [Linx 矩阵乘](../../src/pycircuit/wse-lite/workloads/tile/matmul.pto)，
从 X 和 W 产生 16×16 FP32 的 Y。各核将自己的 Y 复制到本地 G，
再通过 PGAS 单播向其余三核写入各自的列分区。每核以 16×64 的 G 与预取的 V 计算 Z。
只跟踪依赖、资源、地址和时序。12 笔远端写共传输 12,288 字节，按行分为 384 片，
合计经过 512 跳。

[输入生成器](../../src/pycircuit/wse-lite/workloads/tile/examples.py)根据[发送顺序](../../src/pycircuit/wse-lite/workloads/tile/allgather-batches.json)
生成五份普通部署文件。上一批的远端写均可见后，下一批的发送请求才能就绪。
本核等待只要求本核收到三笔贡献，全组等待要求全部 12 笔完成。所有方案的 Z 写回都等全组传输结束。

下表从共同的通信启动事件 S 计时。在默认参数下 S 为程序开始后的第 35 拍。
CLI 的 `cycles` 和 Perfetto 时间从程序开始计。例如 8 批本核等待最后写回为 35 + 300 = 335 拍。

| 部署文件 | 通信和同步条件 | 最后远端写 | 核 0、1、2、3 开始读 G | 最后写回 Z |
| --- | --- | ---: | --- | ---: |
| `direct-serial.json` | 12 批串行 | 412 | 381、416、346、311 | 436 |
| `direct.json` | 8 批，本核等待 | 276 | 245、280、210、175 | 300 |
| `direct-paired.json` | 6 批，对角传输成对就绪 | 272 | 243、276、208、175 | 296 |
| `direct-group-wait.json` | 8 批，全组等待 | 276 | 280、280、280、280 | 300 |
| `direct-delayed-write.json` | 8 批，最后一笔写入延后 2 拍 | 278 | 245、282、210、175 | 302 |

## 争用和交付

6 批方案的第 5 批同时请求 0 → 3 和 1 → 2，路径分别为 0 → 1 → 3 和 1 → 0 → 2。
若同时发送，第 138 个通信周期内节点 0 和 1 都要同时注入和转发。
这里把 S 后首个占用周期记作第 1 拍。该检查描述原计划的需求。

通用引擎按端口空闲时间推迟注入。第 5、6 批各有一笔等 33 拍，实际占用无重叠。
[端到端测试](../../src/pycircuit/wse-lite/tests/tile_sim.py)同时检查原计划的争用和完成后的交付。
[独立逐拍参考](../../src/wse_model/noc/unicast.py)验证每笔传输的最早可行发射时间。
模型没有模拟逐跳排队，真实硬件的争用代价仍待确认。
