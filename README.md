> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 代煎药包取件入口实验分流

代煎中心寄取运营员在系统中处理绑定家庭领药账户的取件引导曝光回执。家庭账户稳定分桶。同一运力实验组只保留一个入口，柜机错误或分流偏差触发稳定取件页。系统给出带互斥归属和降级原因的药包领取入口决定。

## 启动

```sh
docker compose up -d --build
docker compose exec -T app pharmapick status
docker compose exec -T app pharmapick demo
docker compose exec -T app pytest -q
```

本机接口 [API 文档](http://localhost:18210/docs)。服务使用一个本地 SQLite 数据库，Docker 卷 `desk-state` 保存发布和业务回执。`demo` 使用临时库执行开库、提交、变更、复查和切换五步，打印 JSON。演示数据的业务时钟为 2030 年 6 月 5 日。

## 操作

```sh
docker compose exec -T app pharmapick pickup-entry --from sample_data/first-entrance-request.json --groups entrance-desk
docker compose exec -T app pharmapick history
docker compose exec -T app pharmapick publish --from sample_data/entrance-change-notice.json
docker compose exec -T app pharmapick switch --generation 1 --cursor 2
```

`publish` 接受 `--from -` 读取标准输入。退出码 2 表示业务字段无法验证，3 表示游标或幂等标记冲突，4 表示输入文件或状态库不可用。JSON 回执的主列表为 `pickup_entry`。在已有数据的库中发布时，应先读取 `status` 并更新变更单里的 `expected_cursor`。

本地 Python 3.12 也可直接运行 `pip install -r requirements.txt`、`pip install --no-deps -e .`、`pharmapick seed` 和 `pharmapick demo`。默认数据库路径 `state/pharmapick.sqlite`，可用环境变量 `APP_DB` 或 CLI `--db` 指定。

## HTTP 入口

`POST /entrance/pickup-entry` 接收查询。读取当期回执用 `GET /entrance/receipts/{identity}?scope=willow-clinic`。写操作 `POST /entrance/publications` 和 `POST /entrance/edition-switch` 需要值班凭据。设置 `.env` 的 `APP_OPERATOR_TOKEN` 及授权组 `APP_OPERATOR_GROUPS` 后重建服务，传 `Authorization: Bearer <值班凭据>`。预览样例所需业务授权组为 `entrance-desk`。

匿名查询使用 `public` 主体，只读取公开资料。`APP_READERS_JSON` 可配置令牌到 `subject` 和 `groups` 的映射。权限由服务端映射解析。值班端可固定 `at` 回放业务，普通查询由服务端取当前时间。本地 CLI 由持有数据库文件权限的操作者使用。
