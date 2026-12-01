# 代煎药包取件入口实验分流的请求和发布契约

## pickup-entry 请求字段

| 字段 | 类型 | 样例 |
|---|---|---|
| `clinic` | 业务范围编码 | `willow-clinic` |
| `subject` | 稳定业务主体编码 | `preview-operator` |
| `text` | 查询原文，最多 1000 字符 | `pickup` |
| `at` | 含时区偏移的时间，仅值班回放使用 | `2030-06-05T14:00:00Z` |
| `request_id` | 当期幂等键，可选 | `desk-preview` |
| `limit` | 1 到 30 条 | `3` |

`facts` 接受下表字段，数字必须有限，时间统一转为 UTC。`!` 或 `-` 可在单独的检索词前表示排除。普通查询的业务时点由服务器确定。

| 业务字段 | 类型 | 示例 |
|---|---|---|
| `kiosk_type` | `text` | `"wall-kiosk"` |
| `needs_proxy` | `flag` | `true` |
| `cold_pack` | `flag` | `true` |
| `arrive_at` | `time` | `"2030-06-05T14:20:00Z"` |

## 状态与生效

`publication` 唯一标记一张变更单，`expected_cursor` 是发单时查询到的记录游标。`changes` 包含 `put` 和 `delete` 操作。`entrance` 是主记录类型，属性明细可查看 `sample_data/entrance-opening.json`。`alias` 指向主记录，`signal` 保存上游观测，`block` 保存独立运行禁用。一个变更单内同一记录只接受一次。非法普通录入按行隔离，破损停用命令使整张变更单回滚。

发布和代际切换串行提交。`generation` 表示被读到的目录，`cursor` 表示最近成功的目录写操作。切换旧代际时当前停用登记仍然生效。`valid_from` 包含起始时点，`valid_until` 到达即失效。读取方先锁定一个发布视图，再沿检索、资质判断、结果编排及回执写入传递版本。

## 归属与实验接管

家庭在同一运力组（`mutex`）内只保留一个生效归属，记录在 `entrance_assignments`，主键为范围、主体与运力组。归属一旦建立，等到同运力组的实验上线后，分到新实验也按接管规则处理：

- 新实验的 `launch_priority`（缺省 0）严格高于当前归属的实验时，立即接管该家庭；不等待旧实验观测窗结束，避免高优实验错过放量。
- 优先级相同或更低时，家庭保留首次命中的实验，避免重复查询来回换组。
- 当前归属的实验被停用或过期后不再出现在可裁决候选里，任何仍然生效的实验都可以接手，家庭不会滞留在稳定页。
- 接手的实验参数非法（如 `variant_basis_points` 越界）时，决定回落到 `serve-stable-pickup`，`selection.reason` 为 `malformed_policy`。

分桶只取决于 `salt`、范围和主体；固定实验配置下换终端、换幂等键或重启服务，`bucket` 与 `arm` 都不变。

## 结果

正常动作 `route-herbal-pickup` 会返回 `pickup_entry` 及入选来源。无法自动裁决时返回 `serve-stable-pickup`，`reasons` 按业务拒绝原因汇总。回执绑定主体、即时授权组和发布游标，重试相同幂等键可凭回执复现当期决策。`as_of` 为决策时点，`decision_window` 列明复核截止时点。授权变化、运行禁用生效、归属被其他实验接管或回执到期后，重新查询需要使用新的幂等键。

实际曝光写入 `POST /entrance/receipts/{identity}/exposure` 或 `pharmapick observe`。曝光须落在裁决后十五分钟内。同一回执只计一次。超过失败比例或样本配比分布失衡时回落到稳定入口。只允许当前仍持有该运力组归属的回执上报曝光；已被接管的旧回执上报 `unknown_or_invalidated_receipt`，这样同一家庭在同一观测窗里不会成为两个实验的样本。

值班签收可调用 `POST /entrance/receipts/{identity}/handoff-kiosk?scope=willow-clinic`，请求体为 `{"choice":"候选标识"}`。调用者须具备当期回执的主体和授权组。服务保存首次签收时间、回执版本及业务证据。
