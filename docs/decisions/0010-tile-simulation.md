# 0010. Linx Tile 计算与逐 flit 的 NoC 仿真

WSE-Lite 的实验目标 `tile` 用于在固定硬件参数下比较编译器调度。
[四核对照](0009-allgather-direct.md)、144 核直发、环形接力和独立矩阵乘共用一条执行路径。
原有 `core` 和 `soc` 的范围见[决策 0008](0008-wse-lite-execution-boundary.md)。
设计背景见[系统白皮书](../design/wse-system-architecture-whitepaper.md) §3.4、§4.5 和 §5。

## 输入和调度

| 输入 | 决定的内容 |
| --- | --- |
| PTOAS Linx `.pto` | 函数、形参、二维 FP32 形状、局部 Tile 和读写关系，使用 PTOAS 解析并校验 |
| 部署 JSON 与输入数组 | 网格、核号、缓冲区地址和分区、调用、单播、同步依赖及各核初始数据 |
| [机器参数](../../src/pycircuit/wse-lite/workloads/tile/architecture.json)和[网络常量](../../src/pycircuit/wse-lite/model/config.py) | PGAS 窗口、核内资源及时延、链路时延、队列深度和每片有效字节数 |

当前支持直线执行的 Linx 子集。跨核任务由部署文件补充。同一组实验固定网格和机器参数。
软件选择数据放置、通信对、批次、接力顺序和等待条件，硬件逐跳按目的地址转发。

1. [程序装载器](../../src/pycircuit/wse-lite/tile/program.py)按任务定义顺序绑定读写版本。
   局部 Tile 写完并经 TMU 发布后才能消费。覆盖写须等已有读者结束，远端传输保留源视图直到目的写入可见。
2. [事件调度器](../../src/pycircuit/wse-lite/tile/engine.cpp)在前驱全部完成时放行任务，同拍按任务序号处理。
   核内操作经[临时适配器](../../src/pycircuit/wse-lite/tile/tilesim_adapter.py)交给 TileSim，按物理核和执行资源排程，
   完成时由 [C++ 数值实现](../../src/pycircuit/wse-lite/tile/values.hpp)执行 FP32 运算。TMU 只模拟版本和发布资源，尚未覆盖完整乱序窗口、实体寄存器分配和缓存。
3. 就绪的远端 PUT 在源核排队。C++ 将生成的 pyCircuit 节点按网格连接，各节点独立保存状态、共享时钟。
   只要有排队命令、在途数据或未返回的 ACK，网络就逐拍运行。网络空闲时可跳到下一个核内完成事件。

## PGAS 和路由器

[pyCircuit 节点](../../src/pycircuit/wse-lite/model/soc/flit.py)沿用 [PR #6](https://github.com/PTO-ISA/wse-model/pull/6)
的 PGAS 请求与应答机制，与原有 Router 共用[逐输出端口轮询仲裁](../../src/pycircuit/wse-lite/model/soc/arbitrate.py)。
这里实现 PUT 和 ACK，未覆盖 GET、完整收件箱或 DDS 资源。以下为本实验固定的建模假设。

- 每核一个 1 MiB 地址窗口，一个发送器按行分片，每片最多 52 字节。每个源核最多有 8 笔已接受但尚未确认的 PUT。
- 地址窗口确定目的核。XY 路由先横后纵，各方向的请求与应答分别使用深度为 4 的入口 FIFO，链路时延为 1 拍。
  每个物理输出端口每拍最多通过一个 flit，ACK 优先。下游队列满时逐跳反压，不同输出可并发。
- flit 携带任务号、地址、偏移、长度和末片标记。张量字节保存在 C++ 缓冲区，按实际交付的 flit 核验并写入对应片段。
  接收端默认可写，本地出队后 1 拍写入可见，可对末片另加延迟。末片可见后放行目的端依赖并产生 ACK，ACK 返回源端释放在途名额。
  `cycles` 记录最后一个任务完成的时刻，`drained` 还要等所有 ACK 返回。

## 144 核验证与适用范围

[示例](../../src/pycircuit/wse-lite/workloads/tile/examples.py)将 144 个逻辑核按行编号，组成均匀的 12×12 网格。
直发按循环移位顺序向各目的核排队，不设四核示例的批间屏障。接力只向下一核单播，收到对应分区后才能继续转发。
两组均交付 20,592 笔 PUT、21,086,208 字节和 658,944 个数据 flit，收回 20,592 个 ACK。

| 调度 | 数据 flit 累计跳数 | ACK 累计跳数 | 程序完成周期 | 全部核数值 |
| --- | ---: | ---: | ---: | --- |
| 直发 | 5,271,552 | 164,736 | 32,975 | 通过 |
| 环形接力 | 1,308,736 | 40,898 | 5,380 | 通过 |

[NumPy 参考](../../src/pycircuit/wse-lite/tests/numerical.py)从原始输入独立计算每核 Y，按源核号拼接 G，再计算每核 Z。
示例输入让结果可由 FP32 精确表示，三个缓冲区逐元素核对。运行方法见 [README](../../src/pycircuit/wse-lite/README.md)。

12×12 是规模验证采用的逻辑布局，尚未模拟跨光罩边界的链路差异。
从 4 核到 144 核，消费矩阵乘的 K 从 64 增至 2304，模型仍按每次矩阵乘 4 拍计。
上述周期用于比较给定部署，核内耗时、端点带宽和物理拓扑尚待实机标定。

## 外部依赖

[临时核模型](../../src/pycircuit/wse-lite/tile/tilesim_adapter.py)使用外部提供且未经修改的 TileSim 快照，
原压缩包 SHA-256 为 `121002792abb95c491124d2491526dfcb7a6f464738f96653511bed4c25b2fc6`。
适配器调用 `EventEvaluator` 的内部排程接口，替换版本后需重新验证。

使用 LLVM/MLIR 22.1.8 构建锁定的 pyCircuit 时，Clang 需要上游的显式 DenseMap 初始化修复
`34eebd9e`。macOS 的 libc++ 还需要将 `WorkExecutor.h` 中的
`batch.failure.swap(error)` 改为 `std::swap(batch.failure, error)`。这些兼容调整仅适用于外部 SDK。
