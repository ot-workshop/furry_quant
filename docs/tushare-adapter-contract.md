# Tushare 适配器契约

本文记录当前 Tushare 适配器的配置、请求、字段规范化与离线测试边界。实现位于 `src/finance_quant/data/providers/`，对应测试为 `tests/test_tushare_provider.py`。

## 公共接口

`TushareSettings.from_env(env_file: Path | None = None)`：读取 TUSHARE_TOKEN、TUSHARE_HTTP_URL，可用 python-dotenv（已安装）读取本地 .env，进程环境优先。token 不在 repr 中显示。URL 默认 https://api.tushare.pro；第三方配置要求 https、无 userinfo/query/fragment。无 token 报易懂的配置错误，不回显值。

`TushareProvider(settings, min_interval=0.35, client=None)`：通过 `ts.pro_api(settings.token, timeout=20)` 创建第三方兼容服务客户端，并仅在该适配器内设置 `_DataApi__http_url`。允许注入模拟 client 供离线测试。

`provider.query(api_name: str, *, fields: str = "", **params) -> pd.DataFrame`：官方主源使用标准 HTTPS JSON 请求直达 `https://api.tushare.pro` 根路径，禁止重定向；避免本机 SDK 中的代理路径/额外参数影响官方调用。显式配置的第三方兼容服务保留 SDK 调用方式。按配置限制最小调用间隔；不记录 token，也不在异常中回显参数或响应正文。公开异常类型为 `TushareProviderError`。空结果是空 `DataFrame`，由上层决定是否可接受。限频与临时传输错误最多重试 2 次；限频退避等待 5 秒、10 秒，传输错误使用短退避；权限和参数错误不重试。接口名需通过严格标识校验。

可定义 `normalize_daily(raw)`、`normalize_adj_factor(raw)`、`normalize_calendar(raw)`、`normalize_index_daily(raw)`、`normalize_daily_basic(raw)`。

标准行情结果：instrument（600000.SH -> SH600000）、date（无时区日期Timestamp）、open/high/low/close/pre_close、volume（Tushare手数乘100为股）、amount（千元乘1000为元），change（pct_chg除100）。OHLC必须有限正数，volume允许0由后续判定停牌，重复instrument/date拒绝。缺列、非法代码/日期、非数值价格必须明确报错。不要用forward fill。

复权：instrument/date/adj_factor（原始累计因子，不直接当Qlib $factor）；日历：date/is_open（布尔）；每日指标：instrument/date，加pe_ttm/pb/total_mv字段，总市值由万元乘10000转为元，缺失估值保留NaN，不填0；指数行情与股票日线同价格字段，成交量由手转股、金额由千元转元。

离线测试使用注入的模拟 client，不访问外网；至少覆盖调用参数、错误不泄露 token、缺少 token/不安全 URL、字段单位、日期、代码、重复行、非法价格及空响应。还要验证限频最多重试两次并按 5 秒和 10 秒退避，权限或参数错误不重试。测试不得打印或断言真实凭据。
