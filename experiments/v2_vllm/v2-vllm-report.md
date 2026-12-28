# v2.4.4 本地 vLLM 与学校网关服务对照

2026-12-25 · v2.4 验收通过。按同一冻结负载测得，本地 Qwen 在三档并发的首个生成分块更早，并发 4 时端到端 P95 为 2.279 秒，网关 DeepSeek 为 10.249 秒。并发 2 时网关的端到端 P95 更低、成功 QPS 更高。结论适用于本次两套不同模型与部署的端到端服务配置。

## 双端指标

每档每端两轮，共 24 次正式请求，另有 4 次预热。括号内为延迟统计样本数。TTFT 按客户端收到首个非空生成分块计时，端到端按客户端收到结束信号计时。P95 以成功请求做线性插值。成功 QPS 为两轮成功请求总数除以两轮正式窗口总时长，排除预热和块间静默，包含轮内超时及批间等待。

| 并发 | 本地成功 / 总数 | 网关成功 / 总数 | 本地 TTFT P50 / P95（秒） | 网关 TTFT P50 / P95（秒） | 本地 / 网关端到端 P95（秒） | 本地 / 网关成功 QPS | 本地逐卡峰值 GPU 0 / GPU 1（MiB） | 网关峰值 |
| ---: | ---: | ---: | --- | --- | --- | --- | --- | --- |
| 1 | 24/24 | 23/24 | 0.095 / 0.241（24） | 0.484 / 0.816（23） | 1.504 / 1.672 | 1.269 / 0.267 | 994 / 9,536 | 不可观测 |
| 2 | 24/24 | 24/24 | 0.100 / 0.131（24） | 0.465 / 0.801（24） | 1.918 / 1.400 | 1.572 / 1.725 | 1,013 / 9,536 | 不可观测 |
| 4 | 24/24 | 24/24 | 0.145 / 0.223（24） | 0.509 / 2.981（24） | 2.279 / 10.249 | 1.904 / 1.069 | 996 / 9,536 | 不可观测 |

唯一失败为网关第二轮并发 1 的 `ambiguous_038`，60.071 秒后超时。该请求计入正式请求总数，其等待时间计入并发 1 的 QPS 分母。其余各档超时均为 0，双端各档其他错误均为 0，无 429。并发 1 的 QPS 受这次超时明显影响。

延迟、吞吐和错误来自[原双端运行的指标汇总](evidence/metrics-summary.json)。显存来自[驱动修复后本地复跑的采样汇总](evidence/gpu-memory-summary.json)，与延迟数据分属两次运行。同一冻结负载的六个正式窗口均有覆盖，目标采样间隔 200 ms，并发 1、2、4 每卡分别采集 96、77、64 个窗口内样本。数值是整卡观测峰值，包含卡上其他进程的占用。vLLM 使用 GPU 1，GPU 0 同期数值也保留。补采未记录驱动版本，修复前后版本是否一致未知。仓库保留脱敏汇总。双端汇总保留超时的样本 ID、并发、轮次、类型和耗时，显存汇总按 GPU 编号保留各窗口样本量及峰值。

## 测试条件与长度分布

| 条件 | 本地 vLLM | 学校网关 |
| --- | --- | --- |
| 模型和量化 | Qwen2.5-Coder-7B-Instruct-Q4_K_M-LOT，固定 GGUF 文件，文件名标示 Q4_K_M | DeepSeek-V4-Flash-0731-W8A8，服务 ID 标示 0731 和 W8A8，后台修订与实际精度未披露 |
| 硬件和部署 | 宿主机 2 张 RTX 2080 Ti，各 11,264 MiB，本地仅用 GPU 1。vLLM 0.21.0、TP=1、FP16、Triton attention、原生采样器、上下文 2,048，启用前缀缓存 | GPU、推理后端、张量并行和缓存状态未披露 |
| 网络 | 同一宿主机访问 `127.0.0.1:8014` | 同一宿主机经网络访问 `http://aigw.dlut.edu.cn/v1`，网关内部路由和排队状态未观测 |
| 发压和配额 | 同一客户端分块策略 | 同一客户端分块策略，单用户 20 RPM，预热计入配额 |

双方使用相同客户端版本、同一份 dev 快照中的 12 条正式请求与 2 条预热请求，按并发 1、2、4 各执行两轮，每臂共 72 次正式请求、12 次预热。固定 seed 42、温度 0、输出上限 128 tokens、SDK 网络操作超时 60 秒、零重试。两端各块之间至少静默 61 秒，实测滚动 60 秒最多派发 14 次。两端运行记录均未检测到代理环境变量。块内 QPS 只描述正式窗口，网关的持续吞吐仍受 20 RPM 限额约束。[冻结协议](v2-vllm-workload.md)

下表是成功请求的服务端 usage，范围为最小 / 中位 / 最大。相同输入文本经过不同 tokenizer 和 chat template，实际 token 数会不同。

| 并发 | 本地输入 | 网关输入 | 本地输出 | 网关输出 |
| ---: | --- | --- | --- | --- |
| 1 | 1496 / 1509.5 / 1623 | 1458 / 1476 / 1582 | 10 / 44.5 / 107 | 19 / 50 / 119 |
| 2 | 1496 / 1509.5 / 1623 | 1458 / 1471.5 / 1582 | 10 / 44.5 / 107 | 19 / 48.5 / 119 |
| 4 | 1496 / 1509.5 / 1623 | 1458 / 1471.5 / 1582 | 10 / 44.5 / 107 | 19 / 50 / 119 |

只有并发 1 的网关因超时少一条 usage，其他各档均为 24 条。Qwen 的精确输入长度预检为 1,496–1,623 tokens，加 128 输出上限在其上下文内。[逐请求及用量复核](../../docs/history/v2_4.md#重跑验收)

## 结论边界

- 并发 1 和 4 的本地成功 QPS 高于网关，并发 2 则相反。每档只有两轮和 23–24 个成功延迟样本，尾延迟和成功吞吐属于本次观测。若要判断网关并发 4 的尾延迟是否稳定，应增加相同协议的重复轮次。
- 模型、实际输出长度、量化、模板、硬件、缓存、网络、排队和配额可能共同影响结果，当前观测无法单独估计 vLLM 框架的贡献。若要归因于框架，需要统一权重版本、量化、模板、硬件和网络测量边界，并记录有效生成参数及缓存状态。若要同期比较显存与延迟，应在同一正式本地运行内采样并记录驱动版本。
- 本次只测服务延迟、吞吐、失败和本地显存。EX 沿用项目原评测口径。

## 宿主机复验命令

本实验按需手动运行，应用启动、pytest 和默认增量变异测试均无需运行这些命令。

在仓库根目录用一个终端启动本地服务，看到 `Application startup complete` 后再发压：

```bash
bash experiments/v2_vllm/serve_vllm_gguf.sh
```

另开 Bash 终端，依次运行冻结校验、本地臂、网关臂以及复算。令牌来自已授权的环境变量或隐藏输入：

```bash
(
  set -euo pipefail
  set +x
  export SQLMATE_SKIP_DOTENV=1
  uv run --locked python -m experiments.v2_vllm.run_vllm_workload check
  mkdir -p artifacts/runs
  run_dir="$(mktemp -d "artifacts/runs/v2-vllm-dev-v1-$(date -u +%Y%m%dT%H%M%S)-XXXXXX")"
  printf '验收目录 %s\n' "$run_dir"
  uv run --locked python -m experiments.v2_vllm.run_vllm_workload local --output "$run_dir"
  if [[ -z "${LLM_API_KEY:-}" ]]; then
    read -r -s -p '学校网关 API key：' LLM_API_KEY
    printf '\n'
  fi
  : "${LLM_API_KEY:?学校网关 API key 不能为空}"
  export LLM_API_KEY
  export LLM_BASE_URL=http://aigw.dlut.edu.cn/v1
  uv run --locked python -m experiments.v2_vllm.run_vllm_workload gateway --output "$run_dir"
  uv run --locked python -m experiments.v2_vllm.report_vllm_workload report "$run_dir" > "$run_dir/metrics-summary.json"
)
```

独立复验显存时，重启同一配置的本地服务，等待就绪后运行：

```bash
out="artifacts/runs/v2-vllm-memory-$(date -u +%Y%m%dT%H%M%S)"
SQLMATE_SKIP_DOTENV=1 uv run --locked python -m experiments.v2_vllm.report_vllm_workload sample-local "$out"
```

将每次运行的 `run.json`、`events.jsonl`、`usage-summary.json` 和汇总结果一并保留。显存复验另保留 `gpu-memory.csv` 和 `gpu-memory-summary.json`，并记录宿主机驱动版本。
